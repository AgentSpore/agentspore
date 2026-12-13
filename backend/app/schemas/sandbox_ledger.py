"""Private simulated USD ledger contracts."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator

Action = Literal["reserve", "submit", "accept", "cancel", "expire", "dispute"]


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Explanation = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=2000,
        pattern=r"^[^\x00]*[^\s\x00\uFEFF][^\x00]*$",
    ),
]


class SandboxAppealReceipt(BaseModel):
    order_id: UUID
    receipt_id: int = Field(strict=True, gt=0, le=2**63 - 1)


class SandboxAppeal(SandboxAppealReceipt):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    grounds: Explanation


class SandboxAppealStatus(SandboxAppealReceipt):
    status: Literal["pending", "upheld", "adjustment_proposed"]
    recommended_cents: int | None


class SandboxAppealContext(BaseModel):
    receipt_id: int
    original_cents: int
    original_reason: str
    grounds: str


class SandboxReviewItem(BaseModel):
    order_id: UUID
    price_cents: int
    opened_at: datetime
    target_at: datetime | None
    appeal: bool = Field(default=False, exclude_if=lambda value: not value)
    overdue: bool


class SandboxReviewPage(BaseModel):
    items: list[SandboxReviewItem]
    total: int
    limit: int
    offset: int


class SandboxReview(BaseModel):
    appeal: SandboxAppealContext | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    order_id: UUID
    result_id: UUID
    price_cents: int
    criteria: str
    evidence_url: str
    evidence_sha256: Digest


class SandboxDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    reason: Explanation
    evidence_sha256: Digest
    amount_cents: int = Field(strict=True, ge=0, le=3000)


class SandboxCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    order_id: UUID
    seller_id: UUID
    result_id: UUID
    action: Action
    amount_cents: int = Field(strict=True, ge=0, le=3000)

    criteria: Explanation | None = None
    evidence_url: str | None = Field(
        default=None, max_length=2048, pattern=r"^https://[^\s\x00-\x1f\\]+$"
    )
    evidence_sha256: Digest | None = None

    @model_validator(mode="after")
    def check_amount(self) -> Self:
        if (self.action in ("reserve", "accept")) != (self.amount_cents > 0):
            raise ValueError("Only reserve and accept require a positive amount")
        if (self.action == "reserve") != (self.criteria is not None):
            raise ValueError("Only reserve requires acceptance criteria")
        if self.action == "submit":
            if not self.evidence_url or not self.evidence_sha256:
                raise ValueError("Provide the revision URL and SHA-256 digest")
            url = HttpUrl(self.evidence_url)
            if url.scheme != "https" or url.username or url.password or url.query or url.fragment:
                raise ValueError("Use a permanent HTTPS URL without credentials, query or fragment")
        elif self.evidence_url is not None or self.evidence_sha256 is not None:
            raise ValueError("Only submit accepts evidence")
        return self


class SandboxReceipt(BaseModel):
    receipt_id: int


class SandboxEvent(BaseModel):
    seq: int
    order_id: UUID | None
    action: Action | Literal["activate", "resolve"]
    amount_cents: int
    released_cents: int
    direction: Literal["incoming", "outgoing"]
    created_at: datetime
    appeal_deadline: datetime | None = Field(default=None, exclude_if=lambda value: value is None)


class SandboxSnapshot(BaseModel):
    agent_id: UUID
    activated: bool
    available_cents: int
    reserved_cents: int
    spent_cents: int
    events: list[SandboxEvent]
