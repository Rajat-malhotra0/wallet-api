import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import Connection, IsolationLevel
from psycopg.types.json import Jsonb

from app.tracing import RequestTrace

# Keep amounts and balances in JavaScript's safe integer range.
MAX_PAISE = 2**53 - 1


class WalletError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def connect() -> Connection:
    # A waiting idempotent retry needs a fresh snapshot when it reads the stored result.
    db = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5)
    db.isolation_level = IsolationLevel.READ_COMMITTED
    return db


@contextmanager
def write_transaction(trace: RequestTrace) -> Generator[Connection]:
    db = connect()
    trace.mark("Database connected")
    try:
        with db:
            yield db
    except WalletError:
        # The connection context finishes the rollback before we record it.
        trace.mark("Transaction rolled back")
        raise
    trace.mark("Transaction committed")


def create_account(db: Connection) -> dict:
    account_id = uuid4()
    db.execute("INSERT INTO accounts (id) VALUES (%s)", (account_id,))
    return {"id": str(account_id), "balance_paise": 0}


def read_balance(db: Connection, account_id: UUID) -> dict:
    row = db.execute("SELECT balance_paise FROM accounts WHERE id = %s", (account_id,)).fetchone()
    if row is None:
        raise WalletError(404, "account_not_found", "Account does not exist.")
    return {"id": str(account_id), "balance_paise": row[0]}


def deposit(db: Connection, account_id: UUID, amount: int, trace: RequestTrace) -> dict:
    # Add against the current row value so concurrent deposits cannot overwrite one another.
    trace.mark("Requesting atomic balance update")
    row = db.execute(
        """
        UPDATE accounts SET balance_paise = balance_paise + %s
        WHERE id = %s AND balance_paise <= %s
        RETURNING balance_paise
        """,
        (amount, account_id, MAX_PAISE - amount),
    ).fetchone()
    if row is None:
        read_balance(db, account_id)
        raise WalletError(409, "balance_limit_exceeded", "Deposit would exceed the balance limit.")
    trace.mark("Deposit written")
    return {"id": str(account_id), "balance_paise": row[0]}


def transfer(
    db: Connection, source: UUID, destination: UUID, amount: int, trace: RequestTrace
) -> dict:
    if source == destination:
        raise WalletError(422, "same_account", "Source and destination must be different.")

    # All transfers acquire account locks in the same order, including A→B and B→A.
    trace.mark("Requesting account row locks in ID order")
    balances = dict(
        db.execute(
            """
            SELECT id, balance_paise FROM accounts
            WHERE id IN (%s, %s) ORDER BY id FOR UPDATE
            """,
            (source, destination),
        ).fetchall()
    )
    if len(balances) != 2:
        raise WalletError(404, "account_not_found", "Source or destination does not exist.")
    trace.mark("Both account rows locked")
    if balances[source] < amount:
        trace.mark("Transfer refused for insufficient funds")
        raise WalletError(409, "insufficient_funds", "Source has insufficient funds.")

    source_balance = balances[source] - amount
    destination_balance = balances[destination] + amount
    if destination_balance > MAX_PAISE:
        raise WalletError(409, "balance_limit_exceeded", "Transfer would exceed the balance limit.")
    trace.mark("Balance checks passed")

    db.execute("UPDATE accounts SET balance_paise = %s WHERE id = %s", (source_balance, source))
    db.execute(
        "UPDATE accounts SET balance_paise = %s WHERE id = %s", (destination_balance, destination)
    )
    trace.mark("Debit and credit written")
    return {
        "from_account_id": str(source),
        "to_account_id": str(destination),
        "amount_paise": amount,
        "from_balance_paise": source_balance,
        "to_balance_paise": destination_balance,
    }


def apply_once(
    db: Connection,
    key: str | None,
    command: dict[str, Any],
    write: Callable[[], dict],
    trace: RequestTrace,
) -> tuple[dict, bool]:
    if key is None:
        return write(), False

    # A concurrent retry waits on the unique key. A failure rolls back its claim.
    trace.mark("Checking idempotency key")
    claimed = db.execute(
        """
        INSERT INTO idempotency_requests (key, command) VALUES (%s, %s)
        ON CONFLICT (key) DO NOTHING RETURNING key
        """,
        (key, Jsonb(command)),
    ).fetchone()
    if claimed is None:
        saved_command, saved_response = db.execute(
            "SELECT command, response FROM idempotency_requests WHERE key = %s", (key,)
        ).fetchone()
        if saved_command != command:
            raise WalletError(
                409, "idempotency_conflict", "Key already used for a different request."
            )
        trace.mark("Replayed original response from idempotency record")
        return saved_response, True

    trace.mark("Idempotency key reserved")
    response = write()
    db.execute(
        "UPDATE idempotency_requests SET response = %s WHERE key = %s",
        (Jsonb(response), key),
    )
    trace.mark("Saved response for future retries")
    return response, False
