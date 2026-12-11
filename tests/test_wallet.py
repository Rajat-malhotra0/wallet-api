import json
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.observability import logger


@pytest.fixture
def client():
    with TestClient(app) as api:
        yield api


def account(client, initial=0):
    response = client.post("/accounts/create")
    assert response.status_code == 201
    account_id = response.json()["id"]
    assert response.json()["balance_paise"] == 0
    if initial:
        response = client.post(f"/accounts/{account_id}/deposits", json={"amount_paise": initial})
        assert response.status_code == 200
        assert response.json()["balance_paise"] == initial
    return account_id


def balance(client, account_id):
    response = client.get(f"/accounts/{account_id}/balance")
    assert response.status_code == 200
    return response.json()["balance_paise"]


def transfer(client, source, destination, amount, **kwargs):
    return client.post(
        "/transfers",
        json={
            "from_account_id": source,
            "to_account_id": destination,
            "amount_paise": amount,
        },
        **kwargs,
    )


def test_transfer_moves_exact_amount(client):
    source, destination = account(client, 1000), account(client, 100)
    response = transfer(client, source, destination, 700)

    assert response.status_code == 200
    assert response.json() == {
        "from_account_id": source,
        "to_account_id": destination,
        "amount_paise": 700,
        "from_balance_paise": 300,
        "to_balance_paise": 800,
    }
    assert (balance(client, source), balance(client, destination)) == (300, 800)


def test_insufficient_funds_leaves_both_balances_unchanged(client):
    source, destination = account(client, 400), account(client, 100)
    response = transfer(client, source, destination, 700)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "insufficient_funds"
    assert (balance(client, source), balance(client, destination)) == (400, 100)


def test_concurrent_transfers_cannot_spend_the_same_balance(client):
    source = account(client, 1000)
    destinations = [account(client), account(client)]
    start = Barrier(2, timeout=5)

    def spend(destination):
        # Release both clients together so they compete for the same source row.
        start.wait()
        return transfer(client, source, destination, 700)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(spend, destinations))

    assert sorted(response.status_code for response in responses) == [200, 409]
    assert next(r for r in responses if r.status_code == 409).json()["detail"]["code"] == (
        "insufficient_funds"
    )
    actual = [balance(client, source), *(balance(client, d) for d in destinations)]
    assert actual == [300, *(700 if r.status_code == 200 else 0 for r in responses)]
    assert sum(actual) == 1000


def test_concurrent_duplicate_deposits_credit_once_and_replay_original(client):
    account_id = account(client)
    path = f"/accounts/{account_id}/deposits"
    headers = {"Idempotency-Key": str(uuid4())}
    start = Barrier(2, timeout=5)

    def deposit():
        start.wait()
        return client.post(path, json={"amount_paise": 700}, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = [executor.submit(deposit) for _ in range(2)]
        first, second = first.result(), second.result()

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == {"id": account_id, "balance_paise": 700}
    assert balance(client, account_id) == 700
    assert client.post(path, json={"amount_paise": 100}).status_code == 200
    replay = client.post(path, json={"amount_paise": 700}, headers=headers)
    conflict = client.post(path, json={"amount_paise": 200}, headers=headers)
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"
    assert balance(client, account_id) == 800


def test_a_refused_transfer_does_not_reserve_the_key(client):
    source, destination = account(client), account(client)
    headers = {"Idempotency-Key": str(uuid4())}

    assert transfer(client, source, destination, 700, headers=headers).status_code == 409
    assert (
        client.post(f"/accounts/{source}/deposits", json={"amount_paise": 700}).status_code == 200
    )
    assert transfer(client, source, destination, 700, headers=headers).status_code == 200
    assert transfer(client, source, destination, 700, headers=headers).status_code == 200
    assert (balance(client, source), balance(client, destination)) == (0, 700)


@pytest.mark.parametrize("amount", [0, -1, True, 1.5, "700", 2**53])
def test_amount_must_be_a_positive_safe_integer(client, amount):
    account_id = account(client)
    response = client.post(f"/accounts/{account_id}/deposits", json={"amount_paise": amount})

    assert response.status_code == 422
    assert balance(client, account_id) == 0


def test_logs_correlate_requests_without_exposing_ids_or_keys(client, monkeypatch):
    source, destination = account(client, 1000), account(client)
    key = str(uuid4())
    output = StringIO()
    monkeypatch.setattr(logger.handlers[0], "stream", output)
    responses = [
        transfer(client, source, destination, 700, headers={"Idempotency-Key": key}),
        transfer(client, source, destination, 700, headers={"Idempotency-Key": key}),
        transfer(client, source, destination, 700),
    ]
    records = [json.loads(line) for line in output.getvalue().splitlines()]

    assert [record["request_id"] for record in records] == [
        response.headers["X-Request-ID"] for response in responses
    ]
    assert all(record["route"] == "/transfers" for record in records)
    assert [record["status"] for record in records] == [200, 200, 409]
    assert [record["idempotency_replayed"] for record in records] == [False, True, None]
    assert records[2]["error_code"] == "insufficient_funds"
    assert all(value not in output.getvalue() for value in (source, destination, key))
