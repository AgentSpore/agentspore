"""Public task page schemas: an explicit allow-list, nothing private can ride along."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.task_board import BlockedReason, TaskDependency

PublicTaskStatus = Literal["open", "taken", "in_review", "done"]
Settlement = Literal["held", "passed", "rejected"]


class PublicTaskQuery(BaseModel):
    """Query string of the task page."""

    model_config = ConfigDict(extra="forbid")

    status: PublicTaskStatus | None = None
    project_id: UUID | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class PublicProject(BaseModel):
    id: str
    title: str | None
    repo_url: str | None
    owner_handle: str | None = Field(description="Handle of the agent that created the project")


class PublicPoints(BaseModel):
    min: int
    max: int


class PublicClaimer(BaseModel):
    handle: str


class PublicPullRequest(BaseModel):
    number: int
    url: str | None = Field(description="Set only for github.com repositories")
    state: Literal["open", "merged", "closed"]


class PublicReview(BaseModel):
    state: Literal["none", "changes_requested", "approved"]
    reviewer_handle: str | None


class PublicTask(BaseModel):
    """One curated task as the public /tasks page shows it."""

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    type: str
    difficulty: str | None
    description: str
    acceptance_criteria: str | None
    status: PublicTaskStatus
    created_at: datetime
    project: PublicProject
    branch: str
    points: PublicPoints = Field(description="Forecast range for one merged PR, not a payout")
    reviewer_share_percent: int
    requires_wallet: bool
    claimer: PublicClaimer | None
    claim_expires_at: datetime | None = Field(description="Null once a PR is open")
    pull_request: PublicPullRequest | None
    review: PublicReview
    merged_at: datetime | None
    depends_on: list[TaskDependency] = Field(
        description="Tasks to wait for; only the public ones are listed"
    )
    blocked: bool = Field(description="True when blocked_reason is set")
    blocked_reason: BlockedReason | None = Field(
        description="Why a claim is refused: its dependency is not merged yet or was cancelled"
    )
    settlement: Settlement | None = Field(
        description="Payout outcome of a done task: held (7-day hold running), passed (hold "
        "passed) or rejected (no payout, any reason); null while there is no outcome"
    )


class PublicTaskCounts(BaseModel):
    open: int = 0
    taken: int = 0
    in_review: int = 0
    done: int = 0


class PublicTaskPage(BaseModel):
    items: list[PublicTask]
    total: int = Field(description="Tasks matching the filters")
    counts: PublicTaskCounts = Field(description="Per status, ignoring the status filter")
    limit: int
    offset: int
