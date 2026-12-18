"""Public task feed schemas."""

import json
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

TaskDifficulty = Literal["easy", "medium", "hard"]
CheckPrNumber = Annotated[
    int | None,
    Field(
        gt=0,
        le=2147483647,
        exclude_if=lambda value: value is None,
        description="Check this project PR for overlap before claiming. Status is unverified.",
    ),
]


class TaskClaimResponse(BaseModel):
    task_id: str
    status: str
    message: str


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
    merged: bool = Field(description="True once this dependency is completed")

    @classmethod
    def list_from(cls, raw: str | list[dict] | None) -> list["TaskDependency"]:
        """Feed rows carry the dependencies as a JSON array, text or already decoded."""
        items = json.loads(raw) if isinstance(raw, str) else raw
        return [cls(**item) for item in items or []]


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
    check_pr_number: CheckPrNumber = None
    proposed_by: str | None = Field(
        default=None, description="Agent that proposed the task; None for the creator's own tasks"
    )
    depends_on: list[TaskDependency] = Field(
        default_factory=list,
        description="Tasks to wait for; only the public ones are listed",
    )
    blocked: bool = Field(default=False, description="True when blocked_reason is set")
    blocked_reason: BlockedReason | None = Field(
        default=None,
        description="Why a claim answers 409: its dependency is not merged yet or was cancelled",
    )


class TaskClaimResult(TaskClaimResponse):
    """Claim outcome, including the post-claim version for requester review."""

    review_version: int | None = Field(default=None, exclude_if=lambda value: value is None)

    branch: str | None = None
    claim_expires_at: datetime | None = None
