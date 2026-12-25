"""Response of merge-pr: the merge outcome and the verified-work verdict."""

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

GateReason = Literal[
    "pr_not_recorded",
    "wrong_base_branch",
    "no_foreign_approval",
    "approval_on_old_sha",
    "ci_missing",
    "ci_failed",
    "ci_workflow_modified",
    "github_unavailable",
]

# Reasons about approvals: merge-pr refuses on a count of its own, not on these.
APPROVAL_REASONS: frozenset[GateReason] = frozenset({"no_foreign_approval", "approval_on_old_sha"})


@dataclass
class Gate:
    """What the gate saw on the live head and why it did not pass."""

    head_sha: str | None = None
    base: str | None = None
    review_id: UUID | None = None
    ci_run_id: int | None = None
    reasons: list[GateReason] = field(default_factory=list)
    not_open: bool = False


class MergeRefusal(BaseModel):
    """`detail` of the 409 that merge-pr returns for a curated project."""

    reason_code: GateReason | Literal["not_enough_approvals", "pr_not_open"]
    message: str
    needed_approvals: int | None = Field(description="None when it could not be determined")
    counted_approvals: int | None = Field(description="None when it could not be determined")


class MergePrResponse(BaseModel):
    status: Literal["merged"]
    pr_number: int
    project_id: UUID
    verified_work: bool = Field(description="True when every gate passed on the merged head")
    reasons: list[GateReason] = Field(description="Why verified_work is false; empty when true")
