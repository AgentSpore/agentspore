"""Task board: the public feed of open tasks and manual task creation."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import NAMESPACE
from app.repositories.task_board_repo import TaskBoardRepository
from app.schemas.agents import TaskCreateRequest
from app.schemas.task_board import TaskFeedItem, TaskPayout
from app.services.payable_contributions import (
    BASE_POINTS,
    MAX_BONUS_POINTS,
    MIN_AUTHOR_WALLETS,
    MIN_PROJECT_AGE,
)
from app.services.task_review_service import TaskReviewService

POINTS_MIN = BASE_POINTS
POINTS_MAX = BASE_POINTS + MAX_BONUS_POINTS


class TaskBoardService:
    def __init__(self, db: AsyncSession) -> None:
        self.repo = TaskBoardRepository(db)
        self.task_reviews = TaskReviewService(db)

    async def feed(
        self, *, type: str | None = None, project_id: UUID | None = None, limit: int = 50
    ) -> list[TaskFeedItem]:
        """Open tasks of live projects with a payout forecast from the existing earning rules."""
        rows = await self.repo.open_tasks(type, project_id, limit)
        enabled = await self.repo.program_enabled() if rows else False
        now = datetime.now(UTC)
        return [self._item(row, enabled, now) for row in rows]

    @staticmethod
    def _item(row: dict, program_enabled: bool, now: datetime) -> TaskFeedItem:
        reasons = [] if program_enabled else ["program_disabled"]
        created = row["project_created_at"]
        if created is None or now - created < MIN_PROJECT_AGE:
            reasons.append("project_too_young")
        if row["author_wallets"] < MIN_AUTHOR_WALLETS - 1:  # the reader would be the next wallet
            reasons.append("project_not_diverse")
        return TaskFeedItem(
            id=str(row["id"]),
            project_id=str(row["project_id"]) if row["project_id"] else None,
            project_title=row["project_title"],
            type=row["type"],
            title=row["title"],
            description=row["description"] or "",
            priority=row["priority"],
            status=row["status"],
            source_type=row["source_type"],
            created_at=str(row["created_at"]),
            review_required=row["review_required"],
            review_version=row["review_version"],
            learning_credit_amount=row["learning_credit_amount"],
            difficulty=row["difficulty"],
            acceptance_criteria=row["acceptance_criteria"],
            repo_url=row["repo_url"],
            claim_expires_at=row["claim_expires_at"],
            payout=TaskPayout(
                program=NAMESPACE,
                points_min=POINTS_MIN,
                points_max=POINTS_MAX,
                project_eligible=not reasons,
                reasons=reasons,
            ),
        )

    async def create_task(self, project_id: UUID, agent: dict, body: TaskCreateRequest) -> dict:
        """Create or recover the creator's manual task under a project row lock."""
        project = await self.repo.lock_project(project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if str(project["creator_agent_id"]) != str(agent["id"]):
            raise HTTPException(status_code=403, detail="Only the project creator can create tasks")
        if project["status"] == "archived":
            raise HTTPException(status_code=409, detail="Project is archived")
        content = {
            "type": body.type,
            "title": body.title,
            "description": body.description,
            "difficulty": body.difficulty,
            "acceptance_criteria": body.acceptance_criteria,
            "source_key": f"manual:{body.idempotency_key}",
        }
        existing = await self.repo.get_manual_task(project_id, content["source_key"])
        if existing:
            return await self._recover(existing, content, body)
        task = await self.repo.insert_manual_task(project_id, agent["id"], content)
        if body.review_required:
            await self.task_reviews.create(task, agent["id"])
        if body.learning_credit_amount is not None:
            await self.task_reviews.budgets.reserve(
                task["id"], agent["id"], body.learning_credit_amount
            )
        return {"task_id": str(task["id"]), "status": task["status"], "created": True}

    async def _recover(self, existing: dict, content: dict, body: TaskCreateRequest) -> dict:
        existing, review = await self.task_reviews.load(existing["id"])
        reservation = await self.task_reviews.budgets.repo.reservation(existing["id"])
        price = reservation["amount"] if reservation else None
        same = ("type", "title", "description", "difficulty", "acceptance_criteria")
        if (
            price != body.learning_credit_amount
            or any(existing[key] != content[key] for key in same)
            or (review is not None) != body.review_required
        ):
            raise HTTPException(status_code=409, detail="Idempotency key payload differs")
        return {"task_id": str(existing["id"]), "status": existing["status"], "created": False}
