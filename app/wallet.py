import atexit
import os
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Lock
from typing import Any
from uuid import UUID, uuid4

from psycopg import Connection, IsolationLevel
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.tracing import RequestTrace

# Keep amounts and balances in JavaScript's safe integer range.
MAX_PAISE = 2**53 - 1


class WalletError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code

    def record(self) -> dict[str, str]:
        return {"code": self.code, "message": str(self)}


_pool: ConnectionPool | None = None
_pool_lock = Lock()


def _configure(db: Connection) -> None:
    # A waiting idempotent retry needs a fresh snapshot when it reads the stored result.
    db.isolation_level = IsolationLevel.READ_COMMITTED


def _shared_pool() -> ConnectionPool:
    # Opened on first use, so importing the app does not need a database.
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ConnectionPool(
                os.environ["DATABASE_URL"],
                min_size=1,
                max_size=10,
                timeout=5,
                # DATABASE_URL may be a PgBouncer pool, which need not keep prepared statements.
                kwargs={"connect_timeout": 5, "prepare_threshold": None},
                configure=_configure,
                # Replace a connection that died while idle, for example after a database restart.
                check=ConnectionPool.check_connection,
                open=True,
            )
            # Close before interpreter shutdown, or exit stalls waiting for the pool's threads.
            atexit.register(_pool.close)
    return _pool


@contextmanager
def connection() -> Generator[Connection]:
    # Commits on success, rolls back on error, then returns the connection to the pool.
    with _shared_pool().connection() as db:
        yield db


@contextmanager
def write_transaction(trace: RequestTrace) -> Generator[Connection]:
    try:
        with connection() as db:
            trace.mark("Database connection ready")
            yield db
    except WalletError:
        # The pool finishes the rollback before we record it.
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
) -> tuple[dict | WalletError, bool]:
    # A key keeps its first answer, refusals included. The caller raises a refusal after commit.
    if key is None:
        return write(), False

    # A concurrent retry waits on the unique key. A crash rolls back the claim and frees the key.
    trace.mark("Checking idempotency key")
    claimed = db.execute(
        """
        INSERT INTO idempotency_requests (key, command) VALUES (%s, %s)
        ON CONFLICT (key) DO NOTHING RETURNING key
        """,
        (key, Jsonb(command)),
    ).fetchone()
    if claimed is None:
        saved_command, status, saved = db.execute(
            "SELECT command, status_code, response FROM idempotency_requests WHERE key = %s",
            (key,),
        ).fetchone()
        if saved_command != command:
            raise WalletError(
                409, "idempotency_conflict", "Key already used for a different request."
            )
        trace.mark("Replayed original response from idempotency record")
        return (saved if status == 200 else WalletError(status, **saved)), True

    trace.mark("Idempotency key reserved")
    outcome: dict | WalletError
    try:
        # The savepoint undoes any partial write from a refusal but keeps the claimed key.
        with db.transaction():
            outcome = write()
        status, saved = 200, outcome
    except WalletError as refusal:
        outcome, status, saved = refusal, refusal.status, refusal.record()
    db.execute(
        "UPDATE idempotency_requests SET status_code = %s, response = %s WHERE key = %s",
        (status, Jsonb(saved), key),
    )
    trace.mark("Saved response for future retries")
    return outcome, False
