"""Public task feed schemas."""

from datetime import datetime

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


class TaskClaimResult(TaskClaimResponse):
    """Claim outcome; a curated task adds its branch and the claim deadline."""

    branch: str | None = None
    claim_expires_at: datetime | None = None
