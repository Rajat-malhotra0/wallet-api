from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.wallet import MAX_PAISE


class DepositRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_paise: Annotated[int, Field(strict=True, gt=0, le=MAX_PAISE, examples=[1000])]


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
