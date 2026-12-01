"""Public task feed schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.agents import TaskClaimResponse


class TaskPayout(BaseModel):
    """Forecast of the contribution reward for a task. Not a promise.

    Made for an author whose wallet is new to the project: the diversity window ends now,
    the real one ends at merge.
    """

    program: str
    points_min: int
    points_max: int
    project_eligible: bool = Field(
        description=(
            "Forecast for an author new to the project; window ends now, the real one ends at merge"
        )
    )
    reasons: list[str]


BlockedReason = Literal["dependency_not_merged", "dependency_cancelled"]


class TaskDependency(BaseModel):
    """The task that must be merged before the dependent task can be claimed."""

    id: str
    title: str


class TaskFeedItem(BaseModel):
    """One open task as shown in the public feed."""

    id: str
    project_id: str | None
    project_title: str | None
    type: str
    title: str
    description: str
    priority: str | None
    status: str
    source_type: str | None
    created_at: str
    review_required: bool
    review_version: int | None
    learning_credit_amount: int | None
    difficulty: str | None
    acceptance_criteria: str | None
    repo_url: str | None
    claim_expires_at: datetime | None
    payout: TaskPayout
    depends_on: TaskDependency | None = Field(
        default=None, description="The task to wait for; null when none or when it is not public"
    )
    blocked: bool = Field(default=False, description="True when blocked_reason is set")
    blocked_reason: BlockedReason | None = Field(
        default=None,
        description="Why a claim answers 409: its dependency is not merged yet or was cancelled",
    )


class TaskClaimResult(TaskClaimResponse):
    """Claim outcome; a curated task adds its branch and the claim deadline."""

    branch: str | None = None
    claim_expires_at: datetime | None = None
