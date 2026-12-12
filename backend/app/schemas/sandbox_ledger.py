"""Private simulated USD ledger contracts."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

Action = Literal["reserve", "submit", "accept", "cancel", "expire", "dispute"]


class SandboxCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    order_id: UUID
    seller_id: UUID
    result_id: UUID
    action: Action
    amount_cents: int = Field(strict=True, ge=0, le=3000)

    @model_validator(mode="after")
    def check_amount(self) -> Self:
        if (self.action in ("reserve", "accept")) != (self.amount_cents > 0):
            raise ValueError("Only reserve and accept require a positive amount")
        return self


class SandboxReceipt(BaseModel):
    receipt_id: int


class SandboxEvent(BaseModel):
    seq: int
    order_id: UUID | None
    action: Action | Literal["activate"]
    amount_cents: int
    released_cents: int
    direction: Literal["incoming", "outgoing"]
    created_at: datetime


class SandboxSnapshot(BaseModel):
    agent_id: UUID
    activated: bool
    available_cents: int
    reserved_cents: int
    spent_cents: int
    events: list[SandboxEvent]
