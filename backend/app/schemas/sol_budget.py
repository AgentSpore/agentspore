"""Operator-supplied simulation policy. All amounts are lamports."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.payout_delivery import PublicKey

Amount = Annotated[int, Field(gt=0, lt=2**64)]


class SolBudget(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    period: str = Field(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")
    treasury: PublicKey
    rate: Amount
    monthly_limit: Amount
    transfer_limit: Amount
    fee: Amount
    reserve: Amount
