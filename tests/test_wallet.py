import json
import random
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import wallet
from app.main import app
from app.observability import logger


@pytest.fixture
def client():
    with TestClient(app) as api:
        yield api


def account(client, initial=0):
    response = client.post("/accounts")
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


def test_concurrent_transfers_in_both_directions_conserve_money(client):
    accounts = [account(client, 1000) for _ in range(4)]
    rng = random.Random(7)
    # Random pairs put A→B and B→A in the same round, so lock order matters.
    moves = [(*rng.sample(accounts, 2), rng.randint(1, 600)) for _ in range(160)]
    rounds = Barrier(8, timeout=10)

    def send(move):
        rounds.wait()  # Release eight transfers at a time.
        return transfer(client, *move)

    with ThreadPoolExecutor(max_workers=8) as executor:
        responses = list(executor.map(send, moves))

    # A deadlock would surface as a 503, and a lost update as a wrong balance.
    assert {response.status_code for response in responses} <= {200, 409}
    expected = dict.fromkeys(accounts, 1000)
    for (source, destination, amount), response in zip(moves, responses, strict=True):
        if response.status_code == 200:
            expected[source] -= amount
            expected[destination] += amount
        else:
            assert response.json()["detail"]["code"] == "insufficient_funds"
    actual = {account_id: balance(client, account_id) for account_id in accounts}
    assert actual == expected
    assert sum(actual.values()) == 4000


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


def test_a_refused_transfer_keeps_its_answer_for_the_same_key(client):
    source, destination = account(client), account(client)
    headers = {"Idempotency-Key": str(uuid4())}

    refused = transfer(client, source, destination, 700, headers=headers)
    assert refused.status_code == 409
    assert (
        client.post(f"/accounts/{source}/deposits", json={"amount_paise": 700}).status_code == 200
    )
    # A late retry of the refused request must not turn into a payment after a top-up.
    retry = transfer(client, source, destination, 700, headers=headers)
    assert (retry.status_code, retry.json()) == (409, refused.json())
    assert (balance(client, source), balance(client, destination)) == (700, 0)

    new_key = {"Idempotency-Key": str(uuid4())}
    new_attempt = transfer(client, source, destination, 700, headers=new_key)
    assert new_attempt.status_code == 200
    assert (balance(client, source), balance(client, destination)) == (0, 700)


def test_a_crash_rolls_back_the_money_and_frees_the_key(client, monkeypatch):
    source, destination = account(client, 1000), account(client)
    headers = {"Idempotency-Key": str(uuid4())}
    real_transfer = wallet.transfer

    def crash_after_writing(*args):
        real_transfer(*args)
        raise RuntimeError("Simulated crash after the balance update")

    with monkeypatch.context() as patch:
        patch.setattr(wallet, "transfer", crash_after_writing)
        assert transfer(client, source, destination, 700, headers=headers).status_code == 500
    assert (balance(client, source), balance(client, destination)) == (1000, 0)

    assert transfer(client, source, destination, 700, headers=headers).status_code == 200
    assert transfer(client, source, destination, 700, headers=headers).status_code == 200
    assert (balance(client, source), balance(client, destination)) == (300, 700)


def test_opt_in_trace_reports_locks_and_distinguishes_commit_rollback_and_replay(client):
    source, destination = account(client, 1000), account(client)
    key = str(uuid4())
    headers = {"Idempotency-Key": key, "X-Wallet-Trace": "1"}
    locked = "Both account rows locked"
    committed = "Transaction committed"

    def events(response):
        raw_trace = response.headers["X-Wallet-Trace"]
        assert all(value not in raw_trace for value in (source, destination, key))
        steps = json.loads(raw_trace)
        timings = [step["elapsed_ms"] for step in steps]
        assert 0 <= timings[0] <= timings[-1]
        assert timings == sorted(timings)
        assert steps[-1]["event"] == "Response ready"
        return [step["event"] for step in steps]

    success = transfer(client, source, destination, 700, headers=headers)
    assert success.status_code == 200
    recorded = events(success)
    assert recorded.index("Requesting account row locks in ID order") < recorded.index(locked)
    assert recorded.index(locked) < recorded.index("Debit and credit written")
    assert recorded.index("Debit and credit written") < recorded.index(committed)

    refusal = transfer(client, source, destination, 700, headers={"X-Wallet-Trace": "1"})
    assert refusal.status_code == 409
    recorded = events(refusal)
    assert recorded.index(locked) < recorded.index("Transaction rolled back")
    assert committed not in recorded

    replay = transfer(client, source, destination, 700, headers=headers)
    assert replay.json() == success.json()
    recorded = events(replay)
    assert "Replayed original response from idempotency record" in recorded
    assert locked not in recorded
    assert (balance(client, source), balance(client, destination)) == (300, 700)
    assert "X-Wallet-Trace" not in client.get(f"/accounts/{source}/balance").headers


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
