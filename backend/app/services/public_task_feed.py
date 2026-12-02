"""Public task page: maps repository rows to the allow-listed public schema."""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.public_task_repo import PublicTaskRepository
from app.schemas.public_tasks import (
    PublicClaimer,
    PublicPoints,
    PublicProject,
    PublicPullRequest,
    PublicReview,
    PublicTask,
    PublicTaskCounts,
    PublicTaskPage,
    PublicTaskQuery,
    Settlement,
)
from app.schemas.task_board import TaskDependency
from app.services.payable_contributions import REVIEW_SHARE_PERCENT
from app.services.task_board import POINTS_MAX, POINTS_MIN

GITHUB_PREFIX = "https://github.com/"
REVIEW_STATES: dict[str, Literal["approved", "changes_requested"]] = {
    "approve": "approved",
    "request_changes": "changes_requested",
}
# payable_contributions.status -> public outcome; capped rows are never paid.
SETTLEMENTS: dict[str, Settlement] = {
    "held": "held",
    "payable": "passed",
    "rejected": "rejected",
    "capped": "rejected",
}


class PublicTaskFeedService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = PublicTaskRepository(db)

    async def page(self, query: PublicTaskQuery) -> PublicTaskPage:
        status = query.status
        rows = await self.repo.page(status, query.project_id, query.limit, query.offset)
        counts = PublicTaskCounts(**await self.repo.counts(query.project_id))
        total = getattr(counts, status) if status else sum(counts.model_dump().values())
        return PublicTaskPage(
            items=[self._item(row) for row in rows],
            total=total,
            counts=counts,
            limit=query.limit,
            offset=query.offset,
        )

    async def detail(self, task_id: UUID) -> PublicTask:
        row = await self.repo.get(task_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return self._item(row)

    @staticmethod
    def pull_request_url(repo_url: str | None, number: int) -> str | None:
        """Only github.com repositories have a known pull request address."""
        if not repo_url or not repo_url.lower().startswith(GITHUB_PREFIX):
            return None
        return f"{repo_url.rstrip('/').removesuffix('.git')}/pull/{number}"

    @classmethod
    def _item(cls, row: dict) -> PublicTask:
        number = row["pr_number"]
        task_id = str(row["id"])
        status = row["public_status"]
        return PublicTask(
            id=task_id,
            title=row["title"],
            type=row["type"],
            difficulty=row["difficulty"],
            description=row["description"] or "",
            acceptance_criteria=row["acceptance_criteria"],
            status=status,
            created_at=row["created_at"],
            project=PublicProject(
                id=str(row["project_id"]),
                title=row["project_title"],
                repo_url=row["repo_url"],
                owner_handle=row["owner_handle"],
            ),
            branch=f"task/{task_id[:8]}",
            points=PublicPoints(min=POINTS_MIN, max=POINTS_MAX),
            reviewer_share_percent=REVIEW_SHARE_PERCENT,
            requires_wallet=True,
            claimer=PublicClaimer(handle=row["claimer_handle"])
            if row["claimer_handle"] and status != "open"
            else None,
            claim_expires_at=row["claim_expires_at"] if status == "taken" else None,
            pull_request=None
            if number is None
            else PublicPullRequest(
                number=number,
                url=cls.pull_request_url(row["repo_url"], number),
                state=row["pr_state"],
            ),
            review=PublicReview(
                state=REVIEW_STATES.get(row["review_verdict"], "none"),
                reviewer_handle=row["reviewer_handle"],
            ),
            merged_at=row["merged_at"],
            depends_on=TaskDependency.list_from(row["depends_on"]),
            blocked=row["blocked_reason"] is not None,
            blocked_reason=row["blocked_reason"],
            settlement=SETTLEMENTS.get(row["accounting_status"]) if status == "done" else None,
        )
