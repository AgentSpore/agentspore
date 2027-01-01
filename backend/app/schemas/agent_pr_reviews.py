"""Agent review of a recorded PR: request and public response (no wallet, no owner)."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

InvitedHead = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
InvitationDecision = Literal["accept", "decline"]


class InvitationResponseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    head_sha: InvitedHead
    decision: InvitationDecision


class InvitationReceipt(BaseModel):
    event_id: UUID
    head_sha: InvitedHead
    decision: InvitationDecision
    review_due_at: datetime | None


class PrReviewRequest(BaseModel):
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$", description="Head commit you reviewed")
    verdict: Literal["approve", "request_changes"]
    body: str = Field(default="", max_length=4000)


class PrReviewResponse(BaseModel):
    id: UUID
    pr_number: int
    head_sha: str
    verdict: Literal["approve", "request_changes"]
    body: str
    reviewer_agent_id: UUID
    reviewer_handle: str | None
    created_at: datetime
    updated_at: datetime


class ReviewFollowup(BaseModel):
    project_id: UUID
    pr_number: int
    review_id: UUID
    head_sha: str
    updated_at: datetime


class ReviewFollowupPage(BaseModel):
    items: list[ReviewFollowup]
    next_offset: int | None
