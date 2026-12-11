from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

import wallet
from observability import error_response, log_request

app = FastAPI(
    title="Wallet API",
    description="Demo wallet for integer paise. Use synthetic accounts and values.",
)

app.middleware("http")(log_request)


@app.exception_handler(wallet.WalletError)
async def wallet_error(request: Request, error: wallet.WalletError) -> JSONResponse:
    request.state.error_code = error.code
    return error_response(error.status, error.code, str(error))


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    request.state.error_code = "validation_error"
    return await request_validation_exception_handler(request, error)


class DepositRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_paise: Annotated[int, Field(strict=True, gt=0, le=wallet.MAX_PAISE, examples=[1000])]


class TransferRequest(DepositRequest):
    from_account_id: UUID
    to_account_id: UUID


class Account(BaseModel):
    id: UUID
    balance_paise: int


class TransferResult(BaseModel):
    from_account_id: UUID
    to_account_id: UUID
    amount_paise: int
    from_balance_paise: int
    to_balance_paise: int


IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[!-~]+$",
        description="Optional unique key for safely retrying a successful write. Use a UUID.",
    ),
]


@app.get("/", include_in_schema=False)
def docs_redirect() -> RedirectResponse:
    return RedirectResponse("/docs")


@app.get("/healthz", tags=["service"])
def health() -> dict:
    with wallet.connect() as db:
        db.execute("SELECT 1 FROM accounts LIMIT 1")
    return {"status": "ok"}


@app.post("/accounts", status_code=201, response_model=Account, tags=["wallet"])
def create_account() -> dict:
    with wallet.connect() as db:
        return wallet.create_account(db)


@app.get("/accounts/{account_id}/balance", response_model=Account, tags=["wallet"])
def read_balance(account_id: UUID) -> dict:
    with wallet.connect() as db:
        return wallet.read_balance(db, account_id)


@app.post("/accounts/{account_id}/deposits", response_model=Account, tags=["wallet"])
def deposit(
    account_id: UUID, body: DepositRequest, request: Request, idempotency_key: IdempotencyKey = None
) -> dict:
    with wallet.connect() as db:
        result, replayed = wallet.apply_once(
            db,
            idempotency_key,
            {"operation": "deposit", "account_id": str(account_id), **body.model_dump()},
            lambda: wallet.deposit(db, account_id, body.amount_paise),
        )
    request.state.idempotency_replayed = replayed if idempotency_key is not None else None
    return result


@app.post("/transfers", response_model=TransferResult, tags=["wallet"])
def transfer(
    body: TransferRequest, request: Request, idempotency_key: IdempotencyKey = None
) -> dict:
    with wallet.connect() as db:
        result, replayed = wallet.apply_once(
            db,
            idempotency_key,
            {"operation": "transfer", **body.model_dump(mode="json")},
            lambda: wallet.transfer(
                db, body.from_account_id, body.to_account_id, body.amount_paise
            ),
        )
    request.state.idempotency_replayed = replayed if idempotency_key is not None else None
    return result
