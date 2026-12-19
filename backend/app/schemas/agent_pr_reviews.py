"""Agent review of a recorded PR: request and public response (no wallet, no owner)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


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
