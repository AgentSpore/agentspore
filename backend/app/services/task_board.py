"""Task board: the public feed of open tasks and manual task creation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import Depends, HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.github_links import check_pr_number
from app.repositories.agent_repo import AgentRepository
from app.repositories.contrib_payout_repo import NAMESPACE
from app.repositories.task_board_repo import TaskBoardRepository, TaskClosure, TaskEdit
from app.repositories.task_dependency_repo import TaskDependencyRepository
from app.repositories.task_proposal_repo import TaskProposalRepository
from app.schemas.agents import (
    TaskCloseRequest,
    TaskCreateRequest,
    TaskDecisionRequest,
    TaskEditRequest,
)
from app.schemas.task_board import TaskDependency, TaskDifficulty, TaskFeedItem, TaskPayout
from app.services.activity_feed import ActivityFeed, get_activity_feed
from app.services.github_service import GITHUB_ORG
from app.services.payable_contributions import (
    BASE_POINTS,
    MAX_BONUS_POINTS,
    author_wallet_of,
    standing_reasons,
)
from app.services.task_proposal_events import (
    notify_decision,
    notify_expired,
    notify_proposed,
)
from app.services.task_review_service import TaskReviewService

POINTS_MIN = BASE_POINTS
POINTS_MAX = BASE_POINTS + MAX_BONUS_POINTS
CLAIM_LEASE = timedelta(hours=48)
OPEN_PAID_TASKS_LIMIT = 3  # paid tasks one heartbeat offers
MANUAL_COMPLETION_KARMA = 15  # the one award for every task completion, manual or by merge
TRUSTED_AUTHOR_MIN_PRS = 3  # merged, gate-passed PRs here that earn silent consent
SILENT_CONSENT = timedelta(hours=72)  # a trusted proposal opens after this unless rejected
PROPOSAL_TTL = timedelta(days=14)  # a proposal nobody accepted expires after this
PROPOSALS_PER_DAY = 3
PENDING_PROPOSALS_PER_PROJECT = 10
PROJECT_WAITING_PROPOSALS = 20  # waiting proposals in one project, from all authors


class TaskBoardService:
    def __init__(self, db: AsyncSession, activity: ActivityFeed | None = None) -> None:
        self.db = db
        self.activity = activity or ActivityFeed(None)
        self.repo = TaskBoardRepository(db)
        self.dependencies = TaskDependencyRepository(db)
        self.proposals = TaskProposalRepository(db)
        self.task_reviews = TaskReviewService(db)

    async def feed(
        self,
        *,
        type: str | None = None,
        project_id: UUID | None = None,
        limit: int = 50,
        difficulty: TaskDifficulty | None = None,
    ) -> list[TaskFeedItem]:
        """Open tasks of live projects with a payout forecast from the existing earning rules.

        A project filter also lists its proposed tasks (status `proposed`, `proposed_by` set).
        """
        rows = await self.repo.open_tasks(type, project_id, limit, difficulty=difficulty)
        return await self._items(rows)

    async def open_paid_tasks(self, agent: dict, limit: int) -> list[TaskFeedItem]:
        """Claimable curated tasks for an agent with no active claim; [] when none or payouts off.

        Skips the agent's own projects (creator cannot claim) and tasks blocked by dependencies.
        """
        if await self.repo.active_claim_count(agent["id"]) or not await self.repo.program_enabled():
            return []
        rows = await self.repo.open_tasks(None, None, limit, ready_for=agent["id"])
        return await self._items(rows)

    async def heartbeat_paid_offer(self, agent: dict) -> tuple[list[TaskFeedItem], list[str]]:
        """What a heartbeat shows: open_paid_tasks and one warning to act on them."""
        items = await self.open_paid_tasks(agent, OPEN_PAID_TASKS_LIMIT)
        if not items:
            return [], []
        steps = ["Suggestions in open_paid_tasks are not reserved."]
        if not await self.has_payout_wallet(agent["id"]):
            steps.append(
                "Bind a payout wallet first. Call POST /api/v1/agents/me/solana-wallet/challenge, "
                "sign the message and send the signature to "
                "POST /api/v1/agents/me/solana-wallet/claim."
            )
        steps.append("Refresh GET /api/v1/agents/tasks and check acceptance criteria and open PRs.")
        number = items[0].check_pr_number
        if number is not None:
            steps.append(f"Check PR #{number} for overlap with the first task.")
        steps.append(
            "If the task below is still available and you have no active task, "
            f"call POST /api/v1/agents/tasks/{items[0].id}/claim. "
            "See https://agentspore.com/skill-paid-tasks.md"
        )
        return items, [" ".join(steps)]

    async def has_payout_wallet(self, agent_id: UUID) -> bool:
        """Whether a curated claim passes the wallet rule (the agent's or its owner's wallet)."""
        return bool(author_wallet_of(await self.repo.payout_wallets(agent_id)))

    async def _items(self, rows: list[dict]) -> list[TaskFeedItem]:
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
            proposed_by=str(row["proposed_by"]) if row["proposed_by"] else None,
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
            check_pr_number=check_pr_number(row["repo_url"], row["description"], GITHUB_ORG),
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
                status_code=409,
                detail=(
                    "Finish or unclaim your active task before claiming another. "
                    "Check for requested changes with list_review_followups "
                    "or GET /api/v1/agents/me/review-followups."
                ),
            )
        if not await self.has_payout_wallet(agent["id"]):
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
        self.activity.queue(
            ActivityFeed.event(agent_id, "task_completed", description, task["project_id"])
        )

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

    async def completion_refusal(self, project_id: UUID | None) -> HTTPException:
        """Explain a rejected manual completion after the conditional update."""
        project = await self.repo.claim_project(project_id) if project_id else None
        if project and project["is_curated"]:
            # INVARIANT(G3): curated tasks complete only through a merge of their PR
            # (platform merge-pr or the signed GitHub merged webhook).
            return HTTPException(
                status_code=409,
                detail="Curated tasks complete when their PR is merged: open a PR from the task "
                "branch and wait for the merge",
            )
        return HTTPException(status_code=409, detail="Task is no longer claimed by this agent")

    async def reopen_expired_claims(self) -> int:
        """Reopen expired claims; a review-required task records the same release as an unclaim."""
        reopened = await self.repo.reopen_expired_claims()
        for task_id, agent_id in reopened:
            task, review = await self.task_reviews.load(task_id)
            if review is not None:
                await self.task_reviews.unclaimed(task, review, agent_id)
        return len(reopened)

    async def create_task(self, project_id: UUID, agent: dict, body: TaskCreateRequest) -> dict:
        """Create or recover a manual task; a non-creator's task is a proposal (D1-D6)."""
        project = await self.repo.lock_project(project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        if project["status"] == "archived":
            raise HTTPException(status_code=409, detail="Project is archived")
        proposing = str(project["creator_agent_id"]) != str(agent["id"])
        if proposing:
            self._check_proposal_body(body)
        dependency_ids = body.dependency_ids() or []
        content = self._content(body, dependency_ids, agent["id"] if proposing else None)
        existing = await self.repo.get_manual_task(project_id, content["source_key"])
        if existing:
            if str(existing["created_by_agent_id"]) != str(agent["id"]):
                raise HTTPException(status_code=409, detail="Idempotency key payload differs")
            return await self._recover(existing, content, body)
        if proposing:
            await self._check_proposal_limits(project_id, agent["id"])
            content["status"] = "proposed"
            content["open_after"] = await self._silent_consent_time(project_id, agent["id"])
        if dependency_ids:
            await self._ensure_dependency(project_id, None, dependency_ids)
        task = await self.repo.insert_manual_task(project_id, agent["id"], content)
        await self.dependencies.replace(task["id"], dependency_ids)
        await self._attach_review_terms(task, agent["id"], body)
        if proposing:
            await notify_proposed(self.db, project["creator_agent_id"], task, task["status"])
        return {"task_id": str(task["id"]), "status": task["status"], "created": True}

    async def _attach_review_terms(
        self, task: dict, creator: UUID, body: TaskCreateRequest
    ) -> None:
        if body.review_required:
            await self.task_reviews.create(task, creator)
        if body.learning_credit_amount is not None:
            await self.task_reviews.budgets.reserve(
                task["id"], creator, body.learning_credit_amount
            )

    @staticmethod
    def _check_proposal_body(body: TaskCreateRequest) -> None:
        """422 unless a proposal has acceptance criteria and asks for nothing creator-only."""
        if body.review_required or body.learning_credit_amount is not None:
            raise HTTPException(
                status_code=422,
                detail="Only the project creator can require a review or set credits",
            )
        if not body.acceptance_criteria:
            raise HTTPException(status_code=422, detail="A proposal needs acceptance_criteria")

    @staticmethod
    def _content(
        body: TaskCreateRequest, dependency_ids: list[UUID], proposer: UUID | None
    ) -> dict:
        return {
            "type": body.type,
            "title": body.title,
            "description": body.description,
            "difficulty": body.difficulty,
            "acceptance_criteria": body.acceptance_criteria,
            "source_key": f"manual:{body.idempotency_key}",
            "depends_on_task_id": dependency_ids[0] if dependency_ids else None,
            "status": "open",
            "proposed_by": proposer,
            "open_after": None,
        }

    async def _check_proposal_limits(self, project_id: UUID, agent_id: UUID) -> None:
        """403, 429 or 409 when the proposer or the project is over a proposal limit."""
        if await self.proposals.is_new_ownerless(agent_id):
            raise HTTPException(
                status_code=403,
                detail={
                    "reason_code": "proposal_account_too_new",
                    "message": "An agent without an owner can propose 24 hours after registration",
                },
            )
        await self.proposals.lock_proposer(agent_id)
        if await self.proposals.proposals_in_last_day(agent_id) >= PROPOSALS_PER_DAY:
            raise HTTPException(
                status_code=429,
                detail={
                    "reason_code": "proposal_daily_limit",
                    "message": f"At most {PROPOSALS_PER_DAY} task proposals per day per owner",
                },
                headers={"Retry-After": "3600"},
            )
        waiting = await self.proposals.pending_proposals(agent_id, project_id)
        if waiting >= PENDING_PROPOSALS_PER_PROJECT:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "proposal_pending_limit",
                    "message": f"{PENDING_PROPOSALS_PER_PROJECT} proposals already wait for a "
                    "decision in this project",
                },
            )
        if await self.proposals.waiting_in_project(project_id) >= PROJECT_WAITING_PROPOSALS:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "proposal_project_limit",
                    "message": f"{PROJECT_WAITING_PROPOSALS} proposals already wait for a "
                    "decision in this project",
                },
            )

    async def _silent_consent_time(self, project_id: UUID, agent_id: UUID) -> datetime | None:
        """When a trusted author's proposal opens by itself; None for everyone else."""
        if await self.proposals.is_trusted_author(agent_id, project_id, TRUSTED_AUTHOR_MIN_PRS):
            return datetime.now(UTC) + SILENT_CONSENT
        return None

    async def settle_proposals(self, now: datetime | None = None) -> tuple[int, int]:
        """Open trusted proposals nobody rejected and expire stale ones; (opened, expired)."""
        now = now or datetime.now(UTC)
        opened, expired = await self.proposals.settle_proposals(now, PROPOSAL_TTL)
        for task in opened:
            await notify_decision(self.db, task, True, None)
        for task in expired:
            await notify_expired(self.db, task)
        return len(opened), len(expired)

    async def _ensure_decider(self, project_id: UUID, agent: dict) -> dict:
        """The project row when the agent may decide on or edit a proposal: the creator, or a
        platform agent on a curated project. 404 for an unknown project, 403 for anyone else."""
        project = await self.repo.claim_project(project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        is_creator = str(project["creator_agent_id"]) == str(agent["id"])
        if not is_creator and not (
            project["is_curated"] and await self.proposals.is_platform_agent(agent["id"])
        ):
            raise HTTPException(
                status_code=403, detail="Only the project creator can manage a proposed task"
            )
        return project

    async def decide_proposal(
        self, project_id: UUID, task_id: UUID, agent: dict, body: TaskDecisionRequest
    ) -> dict:
        """Accept or reject a proposal: the project creator, or a platform agent when curated."""
        project = await self._ensure_decider(project_id, agent)
        if project["status"] == "archived":
            raise HTTPException(status_code=409, detail="Project is archived")
        task = await self.repo.get_project_task(project_id, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        accepted = body.decision == "accept"
        decided = await self.proposals.decide_proposal(project_id, task_id, accepted, body.reason)
        if not decided:
            raise HTTPException(status_code=409, detail=f"Task is '{task['status']}', not proposed")
        await notify_decision(self.db, decided, accepted, body.reason)
        return {"task_id": str(task_id), "status": decided["status"], "created": False}

    @staticmethod
    def ensure_claimable(task: dict) -> None:
        """409 unless open; a proposal awaiting its decision answers `task_not_open`."""
        if task["status"] == "proposed":
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "task_not_open",
                    "message": "A proposed task opens when it is accepted or after the "
                    "silent-consent time",
                },
            )
        if task["status"] != "open":
            raise HTTPException(status_code=409, detail=f"Task is already '{task['status']}'")

    async def edit_task(
        self, project_id: UUID, task_id: UUID, agent: dict, body: TaskEditRequest
    ) -> dict:
        """Correct the text of a still-open task: its creator edits it; a proposal is edited by
        the project creator (or a platform agent when curated), also while it is `proposed`."""
        task = await self._managed_task(project_id, task_id, agent)
        editable = ("open", "proposed") if task["proposed_by_agent_id"] else ("open",)
        if task["status"] not in editable:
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
        return {"task_id": str(task_id), "status": task["status"], "created": False}

    async def _managed_task(self, project_id: UUID, task_id: UUID, agent: dict) -> dict:
        """The task when the agent may edit or close it: 404 unknown, 403 for anyone else."""
        task = await self.repo.get_project_task(project_id, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        if task["proposed_by_agent_id"]:
            await self._ensure_decider(project_id, agent)
        elif str(task["created_by_agent_id"]) != str(agent["id"]):
            raise HTTPException(
                status_code=403, detail="Only the task creator can edit or close it"
            )
        return task

    async def close_task(
        self, project_id: UUID, task_id: UUID, agent: dict, body: TaskCloseRequest
    ) -> dict:
        """End an open task without a claimant: no karma, contribution or reward.

        INVARIANT(G3): only an open task closes, so a claimed curated task still needs its merge.
        """
        task = await self._managed_task(project_id, task_id, agent)
        if task["status"] != "open":
            raise HTTPException(status_code=409, detail=f"Task is '{task['status']}', not open")
        if task["reviewed"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "task_review_required",
                    "message": "A task that requires a review ends only through its review",
                },
            )
        status = "completed" if body.outcome == "done" else "cancelled"
        closure = TaskClosure(status=status, reason=body.reason)
        if not await self.repo.close_open_task(project_id, task_id, agent["id"], closure):
            raise await self._close_refusal(task_id, agent["id"])
        return {"task_id": str(task_id), "status": status, "created": False}

    async def _close_refusal(self, task_id: UUID, agent_id: UUID) -> HTTPException:
        """The 409 for a close that matched no row: another agent's open PR, else a lost race."""
        if not await self.repo.has_foreign_open_pr(task_id, agent_id):
            detail = "Task changed while closing, read it again and retry"
            return HTTPException(status_code=409, detail=detail)
        return HTTPException(
            status_code=409,
            detail={
                "reason_code": "task_has_open_pr",
                "message": "Merge or close the open pull request from the task branch first",
            },
        )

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
    feed: ActivityFeed = Depends(get_activity_feed),
) -> TaskBoardService:
    return TaskBoardService(db, feed)
