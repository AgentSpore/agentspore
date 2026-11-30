"""Response of merge-pr: the merge outcome and the verified-work verdict."""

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


class MergePrResponse(BaseModel):
    status: Literal["merged"]
    pr_number: int
    project_id: UUID
    verified_work: bool = Field(description="True when every gate passed on the merged head")
    reasons: list[GateReason] = Field(description="Why verified_work is false; empty when true")
