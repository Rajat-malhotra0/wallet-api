from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import wallet
from app.observability import error_response, log_request
from app.schemas import Account, DepositRequest, TransferRequest, TransferResult
from app.tracing import RequestTrace
from app.web import install_pages

app = FastAPI(
    title="Wallet API",
    description="Demo wallet for integer paise. Use synthetic accounts and values.",
    docs_url="/docs/interactive",
)

app.middleware("http")(log_request)
install_pages(app)


@app.exception_handler(wallet.WalletError)
async def wallet_error(request: Request, error: wallet.WalletError) -> JSONResponse:
    request.state.error_code = error.code
    return error_response(error.status, error.code, str(error))


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    request.state.error_code = "validation_error"
    return await request_validation_exception_handler(request, error)


IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[!-~]+$",
        description="Optional unique key per operation. Retries with it get the first answer.",
    ),
]


def respond(
    request: Request, key: str | None, outcome: tuple[dict | wallet.WalletError, bool]
) -> dict:
    result, replayed = outcome
    request.state.idempotency_replayed = replayed if key is not None else None
    if isinstance(result, wallet.WalletError):
        raise result  # Raised after commit, so the saved refusal outlives this request.
    return result


@app.get("/healthz", tags=["service"])
def health() -> dict:
    with wallet.connection() as db:
        db.execute("SELECT 1 FROM accounts LIMIT 1")
    return {"status": "ok"}


@app.post("/accounts", status_code=201, response_model=Account, tags=["wallet"])
def create_account(request: Request) -> dict:
    trace: RequestTrace = request.state.trace
    with wallet.write_transaction(trace) as db:
        result = wallet.create_account(db)
        trace.mark("Account created with zero balance")
    return result


@app.get("/accounts/{account_id}/balance", response_model=Account, tags=["wallet"])
def read_balance(account_id: UUID, request: Request) -> dict:
    trace: RequestTrace = request.state.trace
    with wallet.connection() as db:
        trace.mark("Database connection ready")
        result = wallet.read_balance(db, account_id)
        trace.mark("Balance read")
    return result


@app.post("/accounts/{account_id}/deposits", response_model=Account, tags=["wallet"])
def deposit(
    account_id: UUID, body: DepositRequest, request: Request, idempotency_key: IdempotencyKey = None
) -> dict:
    trace: RequestTrace = request.state.trace
    with wallet.write_transaction(trace) as db:
        outcome = wallet.apply_once(
            db,
            idempotency_key,
            {"operation": "deposit", "account_id": str(account_id), **body.model_dump()},
            lambda: wallet.deposit(db, account_id, body.amount_paise, trace),
            trace,
        )
    return respond(request, idempotency_key, outcome)


@app.post("/transfers", response_model=TransferResult, tags=["wallet"])
def transfer(
    body: TransferRequest, request: Request, idempotency_key: IdempotencyKey = None
) -> dict:
    trace: RequestTrace = request.state.trace
    with wallet.write_transaction(trace) as db:
        outcome = wallet.apply_once(
            db,
            idempotency_key,
            {"operation": "transfer", **body.model_dump(mode="json")},
            lambda: wallet.transfer(
                db, body.from_account_id, body.to_account_id, body.amount_paise, trace
            ),
            trace,
        )
    return respond(request, idempotency_key, outcome)
