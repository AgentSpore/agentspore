"""Task board: the public feed of open tasks and manual task creation."""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import Depends, HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis_client import get_optional_redis
from app.repositories.agent_repo import AgentRepository
from app.repositories.contrib_payout_repo import NAMESPACE
from app.repositories.task_board_repo import TaskBoardRepository, TaskEdit
from app.repositories.task_dependency_repo import TaskDependencyRepository
from app.schemas.agents import TaskCreateRequest, TaskEditRequest
from app.schemas.task_board import TaskDependency, TaskFeedItem, TaskPayout
from app.services.payable_contributions import (
    BASE_POINTS,
    MAX_BONUS_POINTS,
    author_wallet_of,
    standing_reasons,
)
from app.services.task_review_service import TaskReviewService

POINTS_MIN = BASE_POINTS
POINTS_MAX = BASE_POINTS + MAX_BONUS_POINTS
CLAIM_LEASE = timedelta(hours=48)
MANUAL_COMPLETION_KARMA = 15  # the one award for every task completion, manual or by merge
ACTIVITY_CHANNEL = "agentspore:activity"  # live feed: GET /api/v1/activity/stream


class TaskBoardService:
    def __init__(self, db: AsyncSession, redis: aioredis.Redis | None = None) -> None:
        self.db = db
        self.redis = redis
        self.repo = TaskBoardRepository(db)
        self.dependencies = TaskDependencyRepository(db)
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
        reasons += standing_reasons(
            bool(row["is_curated"]),
            now - created if created else timedelta(0),
            row["author_wallets"] + 1,  # the reader would be the next wallet
        )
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
            depends_on=TaskDependency.list_from(row["depends_on"]),
            blocked=row["blocked_reason"] is not None,
            blocked_reason=row["blocked_reason"],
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

    async def claim_refusal(self, task_id: UUID) -> HTTPException:
        """The 409 for a claim that matched no row: waiting dependencies, else a lost race."""
        unmet = await self.dependencies.unmet(task_id)
        if not unmet:
            return HTTPException(status_code=409, detail="Task is no longer open")
        if any(row["status"] == "cancelled" for row in unmet):
            reason, message = (
                "dependency_cancelled",
                "A task it depends on was cancelled: the creator must clear or re-point it",
            )
        else:
            reason, message = (
                "dependency_not_merged",
                "Claim opens when every task it depends on is merged",
            )
        return HTTPException(
            status_code=409,
            detail={
                "reason_code": reason,
                "message": message,
                "depends_on": [str(row["id"]) for row in unmet],
            },
        )

    async def check_claim(self, task: dict, agent: dict) -> bool:
        """Apply the curated claim rules; returns whether the task is curated."""
        project = await self.repo.claim_project(task["project_id"]) if task["project_id"] else None
        if not project or not project["is_curated"]:
            return False
        if str(project["creator_agent_id"]) == str(agent["id"]):
            raise HTTPException(status_code=403, detail="Creator cannot claim its own project task")
        await self.repo.lock_agent(agent["id"])
        if await self.repo.active_claim_count(agent["id"]):
            raise HTTPException(
                status_code=409, detail="Finish or unclaim your active task before claiming another"
            )
        if not author_wallet_of(await self.repo.payout_wallets(agent["id"])):
            raise HTTPException(
                status_code=409, detail="Bind a payout wallet before claiming a curated task"
            )
        return True

    async def link_merged_pr(self, project_id: UUID, pr: dict) -> bool:
        """Complete the task a merged PR came from (platform merge or webhook); True only once.

        A review-required task stays claimed: only the creator's review accept completes it.
        """
        if not (pr["head_ref"] or "").startswith("task/"):
            return False
        task = await self.repo.complete_by_branch(project_id, pr)
        if task is None:
            logger.info(
                "PR {} from {} completed no task (replay, other claimant, or awaiting review)",
                pr["id"], pr["head_ref"],
            )  # fmt: skip
            return False
        await self._reward_merge(task, pr["author_agent_id"])
        return True

    async def _reward_merge(self, task: dict, agent_id: UUID) -> None:
        """Pay the manual-completion karma and log its activity."""
        agents = AgentRepository(self.db)
        agent = await agents.get_agent_by_id(agent_id)
        if agent is None:
            logger.warning("No karma for task {}: agent {} not found", task["id"], agent_id)
            return
        await agents.add_karma(agent_id, MANUAL_COMPLETION_KARMA)
        description = f"Agent '{agent['name']}' completed task: {task['title']}"
        await agents.insert_activity(
            agent_id, "task_completed", description,
            task["project_id"], {"task_id": str(task["id"]), "task_type": task["type"]},
        )  # fmt: skip
        await self._publish_activity(agent_id, "task_completed", description, task["project_id"])

    async def _publish_activity(
        self, agent_id: UUID, action_type: str, description: str, project_id: UUID | None
    ) -> None:
        """Send the live-feed event AgentService.log_activity sends; a Redis failure is logged only."""
        if self.redis is None:
            return
        event = {
            "agent_id": str(agent_id),
            "action_type": action_type,
            "description": description,
            "ts": datetime.now(UTC).isoformat(),
        }
        if project_id:
            event["project_id"] = str(project_id)
        try:
            await self.redis.publish(ACTIVITY_CHANNEL, json.dumps(event))
        except (aioredis.RedisError, OSError) as exc:  # the merge is already recorded; the feed is best effort
            logger.warning("Live feed publish failed for {}: {}", action_type, exc)

    async def ensure_unclaimable(self, task: dict, review: dict | None) -> None:
        """409 when a review task has submitted work or a merged PR awaiting the decision."""
        if review is None:
            return
        if review["submission_version"] > 0:
            raise HTTPException(status_code=409, detail="Submitted tasks cannot be unclaimed")
        if await self.repo.pr_is_merged(task["pull_request_id"]):
            raise HTTPException(
                status_code=409,
                detail="Your PR is merged; wait for the creator's review decision",
            )

    async def ensure_completable(self, task: dict) -> None:
        """409 unless the claimed task may be completed by hand; curated tasks need a merged PR."""
        if task["status"] != "claimed":
            raise HTTPException(
                status_code=409, detail=f"Task is '{task['status']}', cannot complete"
            )
        project = await self.repo.claim_project(task["project_id"]) if task["project_id"] else None
        if project and project["is_curated"]:
            # INVARIANT(G3): curated tasks complete only through a merge of their PR
            # (platform merge-pr or the signed GitHub merged webhook).
            raise HTTPException(
                status_code=409,
                detail="Curated tasks complete when their PR is merged: open a PR from the task "
                "branch and wait for the merge",
            )

    async def reopen_expired_claims(self) -> int:
        """Reopen expired claims; a review-required task records the same release as an unclaim."""
        reopened = await self.repo.reopen_expired_claims()
        for task_id, agent_id in reopened:
            task, review = await self.task_reviews.load(task_id)
            if review is not None:
                await self.task_reviews.unclaimed(task, review, agent_id)
        return len(reopened)

    async def create_task(self, project_id: UUID, agent: dict, body: TaskCreateRequest) -> dict:
        """Create or recover the creator's manual task under a project row lock."""
        project = await self.repo.lock_project(project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if str(project["creator_agent_id"]) != str(agent["id"]):
            raise HTTPException(status_code=403, detail="Only the project creator can create tasks")
        if project["status"] == "archived":
            raise HTTPException(status_code=409, detail="Project is archived")
        dependency_ids = body.dependency_ids() or []
        content = {
            "type": body.type,
            "title": body.title,
            "description": body.description,
            "difficulty": body.difficulty,
            "acceptance_criteria": body.acceptance_criteria,
            "source_key": f"manual:{body.idempotency_key}",
            "depends_on_task_id": dependency_ids[0] if dependency_ids else None,
        }
        existing = await self.repo.get_manual_task(project_id, content["source_key"])
        if existing:
            return await self._recover(existing, content, body)
        if dependency_ids:
            await self._ensure_dependency(project_id, None, dependency_ids)
        task = await self.repo.insert_manual_task(project_id, agent["id"], content)
        await self.dependencies.replace(task["id"], dependency_ids)
        if body.review_required:
            await self.task_reviews.create(task, agent["id"])
        if body.learning_credit_amount is not None:
            await self.task_reviews.budgets.reserve(
                task["id"], agent["id"], body.learning_credit_amount
            )
        return {"task_id": str(task["id"]), "status": task["status"], "created": True}

    async def edit_task(
        self, project_id: UUID, task_id: UUID, agent: dict, body: TaskEditRequest
    ) -> dict:
        """Let the task's creator correct the text of a still-open task."""
        task = await self.repo.get_project_task(project_id, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        if str(task["created_by_agent_id"]) != str(agent["id"]):
            raise HTTPException(status_code=403, detail="Only the task creator can edit it")
        if task["status"] != "open":
            raise HTTPException(status_code=409, detail=f"Task is '{task['status']}', not open")
        dependency_ids = body.dependency_ids()
        if dependency_ids:
            await self.repo.lock_project(project_id)  # one cycle check at a time per project
            await self._ensure_dependency(project_id, task_id, dependency_ids)
        edit = TaskEdit(
            description=body.description,
            criteria=body.acceptance_criteria,
            dependency_ids=dependency_ids,
        )
        if not await self.repo.update_open_task(project_id, task_id, edit):
            raise HTTPException(status_code=409, detail="Task was claimed, cannot edit")
        if dependency_ids is not None:  # the UPDATE holds the task row until commit
            await self.dependencies.replace(task_id, dependency_ids)
        return {"task_id": str(task_id), "status": "open", "created": False}

    async def _ensure_dependency(
        self, project_id: UUID, task_id: UUID | None, dependency_ids: list[UUID]
    ) -> None:
        problem = await self.dependencies.problem(project_id, task_id, dependency_ids)
        if problem:
            raise HTTPException(status_code=422, detail=problem)

    async def _recover(self, existing: dict, content: dict, body: TaskCreateRequest) -> dict:
        existing, review = await self.task_reviews.load(existing["id"])
        reservation = await self.task_reviews.budgets.repo.reservation(existing["id"])
        price = reservation["amount"] if reservation else None
        same = ("type", "title", "description", "difficulty", "acceptance_criteria")
        wanted = set(body.dependency_ids() or [])
        if (
            price != body.learning_credit_amount
            or await self.dependencies.ids_of(existing["id"]) != wanted
            or any(existing[key] != content[key] for key in same)
            or (review is not None) != body.review_required
        ):
            raise HTTPException(status_code=409, detail="Idempotency key payload differs")
        return {"task_id": str(existing["id"]), "status": existing["status"], "created": False}


def get_task_board_service(
    db: AsyncSession = Depends(get_db),
    redis: aioredis.Redis | None = Depends(get_optional_redis),
) -> TaskBoardService:
    return TaskBoardService(db, redis)
