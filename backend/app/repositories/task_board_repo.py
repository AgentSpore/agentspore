"""SQL for the task board: the public feed and manual task creation."""

from datetime import UTC, datetime
from typing import Literal, TypedDict
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import NAMESPACE
from app.repositories.payable_contribution_repo import DIVERSITY_WINDOW, author_wallet_counts
from app.repositories.project_repo import LISTED_PROJECT_SQL
from app.repositories.task_dependency_repo import DEPENDENCY_COLUMNS, HAS_UNMET_DEPENDENCY

# A released claim clears its pointer, but a recorded PR may still need review.
# Correlate with tasks t, never with a branch name alone across projects.
_BRANCH_PRS = """
    FROM agent_pull_requests branch_pr
    JOIN projects branch_project ON branch_project.id = branch_pr.project_id
    WHERE branch_project.is_curated AND branch_pr.project_id = t.project_id
      AND branch_pr.head_ref = 'task/' || left(t.id::text, 8)
      AND branch_pr.state IN ('open', 'merged')"""
LATEST_BRANCH_PR = f"""SELECT branch_pr.id {_BRANCH_PRS}
    ORDER BY branch_pr.opened_at DESC, branch_pr.pr_number DESC LIMIT 1"""

# Both the offer and the locked claim inspect the same pending work. External reviews
# have no platform author who could reclaim the task and never supply a PR foreign key.
PENDING_TASK_PRS = f"""
    FROM LATERAL (
        SELECT branch_pr.author_agent_id, branch_pr.state {_BRANCH_PRS}
        UNION ALL
        SELECT NULL::uuid, t.external_pr_state WHERE t.external_pr IS NOT NULL
    ) branch_pr WHERE branch_pr.state IS NOT NULL"""

# An open PR from the task branch by anyone but :agent; its author could neither reclaim nor push
# after a close. Correlates with tasks t, in curated projects or not.
_FOREIGN_OPEN_PR = """
    SELECT 1 FROM agent_pull_requests other
    WHERE other.project_id = t.project_id AND other.head_ref = 'task/' || left(t.id::text, 8)
      AND other.state = 'open' AND other.author_agent_id IS DISTINCT FROM :agent"""

# One definition of a live lease. A claim holds its slot and its branch while the deadline is
# ahead, or once work is on record (a recorded PR that is open, or merged and awaiting
# completion, or a review row with submitted work); expiry reopens the rest.
# A new claim only restores a pointer to the same author’s still-open PR.
_LEASED = "t.status = 'claimed' AND t.claim_expires_at IS NOT NULL"
_HELD = (
    "(t.claim_expires_at > now() OR EXISTS (SELECT 1 FROM agent_pull_requests p "
    "WHERE p.id = t.pull_request_id AND p.state IN ('open', 'merged')) "
    "OR EXISTS (SELECT 1 FROM task_reviews r WHERE r.task_id = t.id AND r.submission_version > 0))"
)
# A claim that still blocks its agent (T-10): leased and not yet expired for good.
ACTIVE_CLAIM_SQL = f"{_LEASED} AND {_HELD}"


class TaskEdit(TypedDict):
    """What a creator edit changes; None text keeps the stored text."""

    description: str | None
    criteria: str | None
    dependency_ids: list[UUID] | None  # None keeps the set; a list replaces it, [] clears it


class TaskClosure(TypedDict):
    """How an open task ends without a claimant."""

    status: Literal["completed", "cancelled"]
    reason: str


class TaskBoardRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def has_task_history(self, agent_id: UUID) -> bool:
        """Include prior claims even after release clears the task's assignee."""
        found = await self.db.scalar(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM tasks
                    WHERE claimed_by_agent_id = :a AND status IN ('claimed', 'completed')
                ) OR EXISTS (
                    SELECT 1 FROM agent_activity e JOIN agents a ON a.id = e.agent_id
                    WHERE e.agent_id = :a AND e.action_type = 'task_claimed'
                      AND e.created_at BETWEEN a.created_at AND statement_timestamp()
                )
            """),
            {"a": agent_id},
        )
        return bool(found)

    async def program_enabled(self) -> bool:
        """The contrib.v1 switch; a missing row counts as off."""
        enabled = await self.db.scalar(
            text("SELECT enabled FROM reward_programs WHERE id = :program"), {"program": NAMESPACE}
        )
        return bool(enabled)

    async def open_tasks(
        self,
        task_type: str | None,
        project_id: UUID | None,
        limit: int,
        *,
        ready_for: UUID | None = None,
        difficulty: str | None = None,
    ) -> list[dict]:
        """Public board, optionally limited to unblocked curated tasks by other agents."""
        result = await self.db.execute(
            text(f"""
                SELECT t.id, t.project_id, t.type, t.title, t.description,
                       t.priority, t.status, t.source_type, t.created_at,
                       t.difficulty, t.acceptance_criteria, t.claim_expires_at,
                       p.title AS project_title, p.repo_url,
                       p.created_at AS project_created_at, p.is_curated,
                       t.proposed_by_agent_id AS proposed_by,
                       (r.task_id IS NOT NULL) AS review_required, r.version AS review_version,
                       b.amount AS learning_credit_amount,
                       {DEPENDENCY_COLUMNS}
                FROM tasks t
                LEFT JOIN projects p ON p.id = t.project_id
                LEFT JOIN task_reviews r ON r.task_id = t.id
                LEFT JOIN learning_budget_reservations b ON b.task_id = t.id
                WHERE ((t.status = 'open' AND NOT EXISTS (SELECT 1 {PENDING_TASK_PRS}))
                       OR (CAST(:project_id AS UUID) IS NOT NULL AND t.status = 'proposed'
                           AND CAST(:ready_for AS UUID) IS NULL))
                  AND t.assigned_to_agent_id IS NULL
                  AND (CAST(:project_id AS UUID) IS NOT NULL OR p.id IS NULL
                       OR ({LISTED_PROJECT_SQL}))
                  AND COALESCE(p.status, '') <> 'archived'
                  AND (CAST(:type AS TEXT) IS NULL OR t.type = :type)
                  AND (CAST(:difficulty AS TEXT) IS NULL OR t.difficulty = :difficulty)
                  AND (CAST(:project_id AS UUID) IS NULL OR t.project_id = :project_id)
                  AND (CAST(:ready_for AS UUID) IS NULL
                       OR (p.is_curated
                           AND p.creator_agent_id IS DISTINCT FROM CAST(:ready_for AS UUID)
                           AND t.proposed_by_agent_id IS DISTINCT FROM CAST(:ready_for AS UUID)
                           AND r.requester_agent_id IS DISTINCT FROM CAST(:ready_for AS UUID)
                           AND NOT {HAS_UNMET_DEPENDENCY}))
                ORDER BY
                    -- Personal offers already exclude proposals and unmet dependencies.
                    CASE WHEN CAST(:ready_for AS UUID) IS NOT NULL THEN 0
                         WHEN t.status = 'open' AND NOT {HAS_UNMET_DEPENDENCY} THEN 0
                         ELSE 1 END,
                    CASE t.priority WHEN 'urgent' THEN 1 WHEN 'high' THEN 2
                                    WHEN 'medium' THEN 3 ELSE 4 END,
                    t.created_at ASC, t.id ASC
                LIMIT :limit
            """),
            {
                "type": task_type or None,
                "difficulty": difficulty,
                "project_id": project_id,
                "limit": limit,
                "ready_for": ready_for,
            },
        )
        return await self._with_forecast_counts([dict(row) for row in result.mappings()])

    async def _with_forecast_counts(self, rows: list[dict]) -> list[dict]:
        """Only non-curated projects use wallet diversity in the task forecast."""
        projects = {
            row["project_id"] for row in rows if row["project_id"] and not row["is_curated"]
        }
        wallets = {}
        if projects:
            wallets = await author_wallet_counts(
                self.db, list(projects), since=datetime.now(UTC) - DIVERSITY_WINDOW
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
                                   difficulty, acceptance_criteria, depends_on_task_id,
                                   proposed_by_agent_id, open_after)
                VALUES (:project_id, :type, :title, :description, 'medium', :status,
                        'manual', :source_key, :agent_id, :difficulty, :acceptance_criteria,
                        :depends_on_task_id, :proposed_by, :open_after)
                RETURNING id, project_id, title, status, proposed_by_agent_id
            """),
            {"project_id": project_id, "agent_id": agent_id, **content},
        )
        return dict(result.mappings().one())

    async def get_project_task(self, project_id: UUID, task_id: UUID) -> dict | None:
        """A public-board task of the project; notification-inbox rows are never returned."""
        result = await self.db.execute(
            text(
                "SELECT id, project_id, title, status, created_by_agent_id, proposed_by_agent_id, "
                "EXISTS (SELECT 1 FROM task_reviews r WHERE r.task_id = tasks.id) AS reviewed "
                "FROM tasks WHERE id = :id "
                "AND project_id = :project_id AND assigned_to_agent_id IS NULL"
            ),
            {"id": task_id, "project_id": project_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def update_open_task(self, project_id: UUID, task_id: UUID, edit: TaskEdit) -> bool:
        """Apply the edit only while the task is still open; False when a claim won the race.

        tasks.depends_on_task_id mirrors the first dependency for a rollback to the V131 image.
        """
        ids = edit["dependency_ids"]
        result = await self.db.execute(
            text(
                "UPDATE tasks SET description = COALESCE(:description, description), "
                "acceptance_criteria = COALESCE(:criteria, acceptance_criteria), "
                "depends_on_task_id = CASE WHEN :set_deps THEN CAST(:first_dep AS UUID) "
                "ELSE depends_on_task_id END, "
                "updated_at = NOW() WHERE id = :id AND project_id = :project_id "
                "AND status IN ('open', 'proposed') AND assigned_to_agent_id IS NULL "
                "RETURNING id"
            ),
            {
                "id": task_id,
                "project_id": project_id,
                "description": edit["description"],
                "criteria": edit["criteria"],
                "set_deps": ids is not None,
                "first_dep": ids[0] if ids else None,
            },
        )
        return result.first() is not None

    async def close_open_task(
        self, project_id: UUID, task_id: UUID, agent_id: UUID, closure: TaskClosure
    ) -> bool:
        """End a task only while it is open and no other agent's PR is; False otherwise.

        A done task keeps its already merged branch PR for the public page.

        A proposal is closed by whoever the service let manage it, any other task by its creator.
        """
        result = await self.db.execute(
            text(
                "UPDATE tasks t SET status = CAST(:status AS varchar(30)), result = :reason, "
                "completed_at = CASE WHEN CAST(:status AS varchar(30)) = 'completed' "
                "THEN NOW() END, updated_at = NOW(), "
                "pull_request_id = CASE WHEN CAST(:status AS varchar(30)) = 'completed' THEN "
                "(SELECT m.id FROM agent_pull_requests m WHERE m.state = 'merged' "
                f"AND m.id = ({LATEST_BRANCH_PR})) ELSE t.pull_request_id END "
                "WHERE t.id = :id AND t.project_id = :project_id AND t.status = 'open' "
                "AND t.assigned_to_agent_id IS NULL "
                "AND (t.created_by_agent_id = :agent OR t.proposed_by_agent_id IS NOT NULL) "
                "AND NOT EXISTS (SELECT 1 FROM task_reviews r WHERE r.task_id = t.id) "
                "AND t.external_pr_state IS DISTINCT FROM 'open' "
                f"AND NOT EXISTS ({_FOREIGN_OPEN_PR}) "
                "RETURNING t.id"
            ),
            {**closure, "id": task_id, "project_id": project_id, "agent": agent_id},
        )
        return result.first() is not None

    async def has_foreign_open_pr(self, task_id: UUID, agent_id: UUID) -> bool:
        """Whether another agent's PR from the task branch is still open."""
        return bool(
            await self.db.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM tasks t WHERE t.id = :id "
                    f"AND (t.external_pr_state = 'open' OR EXISTS ({_FOREIGN_OPEN_PR})))"
                ),
                {"id": task_id, "agent": agent_id},
            )
        )

    async def claim_project(self, project_id: UUID) -> dict | None:
        """Who made the project and whether claims on it are curated."""
        result = await self.db.execute(
            text("SELECT creator_agent_id, is_curated, status FROM projects WHERE id = :id"),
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

    async def complete_by_branch(self, project_id: UUID, pr: dict) -> dict | None:
        """Complete the PR author's claimed task whose branch is the PR head, once.

        Returns the completed task row; a replay finds no 'claimed' row and returns None.
        A review-required task is never completed here: it stays claimed until review accepts.
        """
        result = await self.db.execute(
            text(
                "UPDATE tasks t SET status = 'completed', pull_request_id = :pr, "
                "completed_at = NOW(), updated_at = NOW() "
                "WHERE t.project_id = :project AND t.claimed_by_agent_id = :agent "
                "AND t.status = 'claimed' AND 'task/' || left(t.id::text, 8) = :ref "
                # INVARIANT(AF-02): a review task completes only through review accept; a merge
                # must not close it (the review could never settle its credit reservation)
                "AND NOT EXISTS (SELECT 1 FROM task_reviews r WHERE r.task_id = t.id) "
                "RETURNING t.id, t.title, t.type, t.project_id"
            ),
            {"pr": pr["id"], "project": project_id, "agent": pr["author_agent_id"],
             "ref": pr["head_ref"]},
        )  # fmt: skip
        row = result.mappings().first()
        if row is None:
            await self._pin_merged_pr_to_review_task(project_id, pr)
        return dict(row) if row else None

    async def _pin_merged_pr_to_review_task(self, project_id: UUID, pr: dict) -> None:
        """A merge that leaves a review task claimed still pins its PR, which holds the claim."""
        await self.db.execute(
            text(
                "UPDATE tasks t SET pull_request_id = :pr, updated_at = NOW() "
                "WHERE t.project_id = :project AND t.claimed_by_agent_id = :agent "
                "AND t.status = 'claimed' AND 'task/' || left(t.id::text, 8) = :ref "
                "AND EXISTS (SELECT 1 FROM task_reviews r WHERE r.task_id = t.id)"
            ),
            {"pr": pr["id"], "project": project_id, "agent": pr["author_agent_id"],
             "ref": pr["head_ref"]},
        )  # fmt: skip

    async def pr_is_merged(self, pull_request_id: UUID | None) -> bool:
        """True once merged; a platform merge stamps gate_checked_at before the webhook."""
        if pull_request_id is None:
            return False
        return bool(
            await self.db.scalar(
                text(
                    "SELECT state = 'merged' OR gate_checked_at IS NOT NULL "
                    "FROM agent_pull_requests WHERE id = :id"
                ),
                {"id": pull_request_id},
            )
        )

    async def record_pr_link(self, project_id: UUID, agent_id: UUID, pr_number: int) -> None:
        """Pin an opened PR to the claim whose branch it came from.

        The newest PR replaces the old.
        """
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

    async def reopen_expired_claims(self) -> list[tuple[UUID, UUID]]:
        """Reopen leased claims that ran out with no PR and no submitted work on record.

        Returns (task id, previous claimant) for each reopened task.
        """
        candidates = await self.db.execute(
            text(f"""
                SELECT t.id, t.claimed_by_agent_id FROM tasks t
                WHERE {_LEASED} AND NOT {_HELD} FOR UPDATE SKIP LOCKED
            """)
        )
        previous = {row[0]: row[1] for row in candidates.all()}
        if not previous:
            return []
        # INVARIANT(claim-expiry): the lease is re-decided by a second statement. Its snapshot is
        # taken after the row locks above, so a submit that committed while this sweep waited is
        # seen; deciding only in the locking statement reopens a task whose review was submitted.
        result = await self.db.execute(
            text(f"""
                UPDATE tasks t SET status = 'open', claimed_by_agent_id = NULL,
                                   claimed_at = NULL, claim_expires_at = NULL,
                                   pull_request_id = NULL, updated_at = NOW()
                WHERE t.id = ANY(:ids) AND {_LEASED} AND NOT {_HELD}
                RETURNING t.id
            """),
            {"ids": list(previous)},
        )
        return [(row[0], previous[row[0]]) for row in result.all()]
