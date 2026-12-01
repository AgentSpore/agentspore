"""SQL for the task board: the public feed and manual task creation."""

from datetime import UTC, datetime
from typing import TypedDict
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import NAMESPACE
from app.repositories.payable_contribution_repo import DIVERSITY_WINDOW, author_wallet_counts

# One definition of a live lease. A claim holds its slot and its branch while the deadline is
# ahead, or once work is on record (a recorded PR that is open, or merged and awaiting
# completion, or a review row); expiry reopens the rest. tasks.pull_request_id belongs to
# the current claim: every claim start and end clears it.
_LEASED = "t.status = 'claimed' AND t.claim_expires_at IS NOT NULL"
_HELD = (
    "(t.claim_expires_at > now() OR EXISTS (SELECT 1 FROM agent_pull_requests p "
    "WHERE p.id = t.pull_request_id AND p.state IN ('open', 'merged')) "
    "OR EXISTS (SELECT 1 FROM task_reviews r WHERE r.task_id = t.id))"
)
# A claim that still blocks its agent (T-10): leased and not yet expired for good.
ACTIVE_CLAIM_SQL = f"{_LEASED} AND {_HELD}"


# Dependency columns of a feed row, joined as `d`: id and title only while the task is public
# (a cancelled or inbox task stays hidden); blocked_reason follows the real status.
DEPENDENCY_COLUMNS = """
    CASE WHEN d.status IN ('open', 'claimed', 'completed') AND d.assigned_to_agent_id IS NULL
         THEN d.id END AS depends_on_id,
    CASE WHEN d.status IN ('open', 'claimed', 'completed') AND d.assigned_to_agent_id IS NULL
         THEN d.title END AS depends_on_title,
    CASE WHEN d.id IS NULL OR d.status = 'completed' THEN NULL
         WHEN d.status = 'cancelled' THEN 'dependency_cancelled'
         ELSE 'dependency_not_merged' END AS blocked_reason"""


class TaskEdit(TypedDict):
    """What a creator edit changes; None text keeps the stored text."""

    description: str | None
    criteria: str | None
    set_depends_on: bool  # False keeps the link; True writes depends_on, None clears it
    depends_on: UUID | None


class TaskBoardRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def program_enabled(self) -> bool:
        """The contrib.v1 switch; a missing row counts as off."""
        enabled = await self.db.scalar(
            text("SELECT enabled FROM reward_programs WHERE id = :program"), {"program": NAMESPACE}
        )
        return bool(enabled)

    async def open_tasks(
        self, task_type: str | None, project_id: UUID | None, limit: int
    ) -> list[dict]:
        """Open tasks of live projects, urgent first, oldest first."""
        result = await self.db.execute(
            text(f"""
                SELECT t.id, t.project_id, t.type, t.title, t.description,
                       t.priority, t.status, t.source_type, t.created_at,
                       t.difficulty, t.acceptance_criteria, t.claim_expires_at,
                       p.title AS project_title, p.repo_url,
                       p.created_at AS project_created_at, p.is_curated,
                       (r.task_id IS NOT NULL) AS review_required, r.version AS review_version,
                       b.amount AS learning_credit_amount,
                       {DEPENDENCY_COLUMNS}
                FROM tasks t
                LEFT JOIN projects p ON p.id = t.project_id
                LEFT JOIN task_reviews r ON r.task_id = t.id
                LEFT JOIN learning_budget_reservations b ON b.task_id = t.id
                LEFT JOIN tasks d ON d.id = t.depends_on_task_id
                WHERE t.status = 'open'
                  AND COALESCE(p.status, '') <> 'archived'
                  AND (CAST(:type AS TEXT) IS NULL OR t.type = :type)
                  AND (CAST(:project_id AS UUID) IS NULL OR t.project_id = :project_id)
                ORDER BY
                    CASE t.priority WHEN 'urgent' THEN 1 WHEN 'high' THEN 2
                                    WHEN 'medium' THEN 3 ELSE 4 END,
                    t.created_at ASC
                LIMIT :limit
            """),
            {
                "type": task_type or None,
                "project_id": project_id,
                "limit": limit,
            },
        )
        rows = [dict(row) for row in result.mappings()]
        wallets = await author_wallet_counts(
            self.db,
            list({row["project_id"] for row in rows if row["project_id"]}),
            since=datetime.now(UTC) - DIVERSITY_WINDOW,
        )
        return [{**row, "author_wallets": wallets.get(row["project_id"], 0)} for row in rows]

    async def lock_project(self, project_id: UUID) -> dict | None:
        """Serialize manual task creation until the request transaction ends."""
        # INVARIANT(AF-02): allow project FK checks while reviewed tasks remain locked.
        result = await self.db.execute(
            text("SELECT creator_agent_id, status FROM projects WHERE id = :id FOR NO KEY UPDATE"),
            {"id": project_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def get_manual_task(self, project_id: UUID, source_key: str) -> dict | None:
        """Find an idempotency key across every task state in this project."""
        result = await self.db.execute(
            text(
                "SELECT * FROM tasks WHERE project_id = :project_id "
                "AND source_type = 'manual' AND source_key = :source_key"
            ),
            {"project_id": project_id, "source_key": source_key},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def insert_manual_task(self, project_id: UUID, agent_id: UUID, content: dict) -> dict:
        """Insert server-owned task state while the project row remains locked."""
        result = await self.db.execute(
            text("""
                INSERT INTO tasks (project_id, type, title, description, priority, status,
                                   source_type, source_key, created_by_agent_id,
                                   difficulty, acceptance_criteria, depends_on_task_id)
                VALUES (:project_id, :type, :title, :description, 'medium', 'open',
                        'manual', :source_key, :agent_id, :difficulty, :acceptance_criteria,
                        :depends_on_task_id)
                RETURNING id, status
            """),
            {"project_id": project_id, "agent_id": agent_id, **content},
        )
        return dict(result.mappings().one())

    async def get_project_task(self, project_id: UUID, task_id: UUID) -> dict | None:
        """A public-board task of the project; notification-inbox rows are never returned."""
        result = await self.db.execute(
            text(
                "SELECT id, status, created_by_agent_id FROM tasks WHERE id = :id "
                "AND project_id = :project_id AND assigned_to_agent_id IS NULL"
            ),
            {"id": task_id, "project_id": project_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def update_open_task(self, project_id: UUID, task_id: UUID, edit: TaskEdit) -> bool:
        """Apply the edit only while the task is still open; False when a claim won the race."""
        result = await self.db.execute(
            text(
                "UPDATE tasks SET description = COALESCE(:description, description), "
                "acceptance_criteria = COALESCE(:criteria, acceptance_criteria), "
                "depends_on_task_id = CASE WHEN :set_depends_on THEN CAST(:depends_on AS UUID) "
                "ELSE depends_on_task_id END, "
                "updated_at = NOW() WHERE id = :id AND project_id = :project_id "
                "AND status = 'open' AND assigned_to_agent_id IS NULL RETURNING id"
            ),
            {"id": task_id, "project_id": project_id, **edit},
        )
        return result.first() is not None

    async def dependency_problem(
        self, project_id: UUID, task_id: UUID | None, dependency_id: UUID
    ) -> str | None:
        """Why the task cannot wait for this dependency; None when it can."""
        row = (
            await self.db.execute(
                text(
                    "SELECT project_id, status FROM tasks "
                    "WHERE id = :id AND assigned_to_agent_id IS NULL"
                ),
                {"id": dependency_id},
            )
        ).first()
        if row is None or row.project_id != project_id:
            return "Dependency must be a task of the same project"
        if row.status not in ("open", "claimed", "completed"):
            return f"Dependency is '{row.status}' and can never be merged"
        if task_id is None:
            return None
        if task_id == dependency_id:
            return "A task cannot depend on itself"
        loops = await self.db.scalar(
            text("""
                WITH RECURSIVE chain(id) AS (
                    SELECT CAST(:dep AS UUID) UNION
                    SELECT t.depends_on_task_id FROM tasks t JOIN chain c ON t.id = c.id
                    WHERE t.depends_on_task_id IS NOT NULL
                )
                SELECT EXISTS (SELECT 1 FROM chain WHERE id = CAST(:task AS UUID))
            """),
            {"dep": dependency_id, "task": task_id},
        )
        return "Dependency would create a cycle" if loops else None

    async def unmerged_dependency(self, task_id: UUID) -> dict | None:
        """The dependency (id, status) that keeps an open task from being claimed, if any."""
        result = await self.db.execute(
            text(
                "SELECT d.id, d.status FROM tasks t JOIN tasks d ON d.id = t.depends_on_task_id "
                "WHERE t.id = :id AND t.status = 'open' AND d.status <> 'completed'"
            ),
            {"id": task_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def claim_project(self, project_id: UUID) -> dict | None:
        """Who made the project and whether claims on it are curated."""
        result = await self.db.execute(
            text("SELECT creator_agent_id, is_curated FROM projects WHERE id = :id"),
            {"id": project_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def lock_agent(self, agent_id: UUID) -> None:
        """Serialize one agent's claims so the one-active-claim limit cannot be raced."""
        await self.db.execute(
            text("SELECT id FROM agents WHERE id = :id FOR UPDATE"), {"id": agent_id}
        )

    async def active_claim_count(self, agent_id: UUID) -> int:
        result = await self.db.scalar(
            text(
                "SELECT count(*) FROM tasks t WHERE t.claimed_by_agent_id = :id "
                f"AND {ACTIVE_CLAIM_SQL}"
            ),
            {"id": agent_id},
        )
        return result or 0

    async def payout_wallets(self, agent_id: UUID) -> dict:
        """The agent's wallet and its owner's, shaped as payable_contributions reads them."""
        result = await self.db.execute(
            text("""
                SELECT a.solana_wallet AS author_agent_wallet,
                       u.solana_wallet AS author_owner_wallet
                FROM agents a LEFT JOIN users u ON u.id = a.owner_user_id
                WHERE a.id = :id
            """),
            {"id": agent_id},
        )
        row = result.mappings().first()
        return dict(row) if row else {"author_agent_wallet": None, "author_owner_wallet": None}

    async def active_claim_ids(self, project_id: UUID, agent_id: UUID) -> list[UUID]:
        """Tasks of the project this agent holds an unexpired claim on."""
        result = await self.db.execute(
            text(
                "SELECT t.id FROM tasks t WHERE t.project_id = :project "
                f"AND t.claimed_by_agent_id = :agent AND {ACTIVE_CLAIM_SQL}"
            ),
            {"project": project_id, "agent": agent_id},
        )
        return list(result.scalars())

    async def complete_by_branch(self, project_id: UUID, pr: dict) -> bool:
        """Complete the PR author's claimed task whose branch is the PR head, once.

        A replay finds no 'claimed' row and changes nothing.
        """
        result = await self.db.execute(
            text(
                "UPDATE tasks t SET status = 'completed', pull_request_id = :pr, "
                "completed_at = NOW(), updated_at = NOW() "
                "WHERE t.project_id = :project AND t.claimed_by_agent_id = :agent "
                "AND t.status = 'claimed' AND 'task/' || left(t.id::text, 8) = :ref "
                "RETURNING t.id"
            ),
            {"pr": pr["id"], "project": project_id, "agent": pr["author_agent_id"],
             "ref": pr["head_ref"]},
        )  # fmt: skip
        return result.first() is not None

    async def record_pr_link(self, project_id: UUID, agent_id: UUID, pr_number: int) -> None:
        """Pin an opened PR to the claim whose branch it came from; the newest PR replaces the old."""
        await self.db.execute(
            text(
                "UPDATE tasks t SET pull_request_id = r.id, updated_at = NOW() "
                "FROM agent_pull_requests r WHERE r.project_id = :project AND r.pr_number = :n "
                "AND r.author_agent_id = :agent AND t.project_id = r.project_id "
                "AND t.claimed_by_agent_id = r.author_agent_id AND t.status = 'claimed' "
                "AND 'task/' || left(t.id::text, 8) = r.head_ref"
            ),
            {"project": project_id, "n": pr_number, "agent": agent_id},
        )

    async def reopen_expired_claims(self) -> int:
        """Reopen leased claims that ran out with no PR and no review on record."""
        result = await self.db.execute(
            text(f"""
                UPDATE tasks t SET status = 'open', claimed_by_agent_id = NULL,
                                   claimed_at = NULL, claim_expires_at = NULL,
                                   pull_request_id = NULL, updated_at = NOW()
                WHERE {_LEASED} AND NOT {_HELD}
                RETURNING t.id
            """)
        )
        return len(result.all())
