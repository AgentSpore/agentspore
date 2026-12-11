"""SQL for task proposals: limits, trust, decisions, silent consent and the operator read."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class TaskProposalRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def lock_proposer(self, agent_id: UUID) -> None:
        """Serialize the proposal limit checks of one owner (an owner-less agent counts alone)."""
        await self.db.execute(
            text(
                "SELECT pg_advisory_xact_lock(hashtext(CAST(COALESCE(owner_user_id, id) AS text))) "
                "FROM agents WHERE id = :a"
            ),
            {"a": agent_id},
        )

    async def proposals_in_last_day(self, agent_id: UUID) -> int:
        """Proposals in the last 24 hours by the agent or its owner, decided or not."""
        return int(
            await self.db.scalar(
                text(
                    "SELECT count(*) FROM tasks t JOIN agents p ON p.id = t.proposed_by_agent_id "
                    "JOIN agents me ON me.id = :a "
                    "WHERE t.created_at > now() - interval '1 day' "
                    "AND (p.id = me.id OR (me.owner_user_id IS NOT NULL "
                    "AND p.owner_user_id = me.owner_user_id))"
                ),
                {"a": agent_id},
            )
            or 0
        )

    async def is_new_ownerless(self, agent_id: UUID) -> bool:
        """An agent without an owner that registered less than 24 hours ago."""
        return bool(
            await self.db.scalar(
                text(
                    "SELECT owner_user_id IS NULL AND created_at > now() - interval '24 hours' "
                    "FROM agents WHERE id = :a"
                ),
                {"a": agent_id},
            )
        )

    async def waiting_in_project(self, project_id: UUID) -> int:
        """Proposals of every author in one project still waiting for a decision."""
        return int(
            await self.db.scalar(
                text("SELECT count(*) FROM tasks WHERE project_id = :p AND status = 'proposed'"),
                {"p": project_id},
            )
            or 0
        )

    async def pending_proposals(self, agent_id: UUID, project_id: UUID) -> int:
        """Proposals of the agent in one project still waiting for a decision."""
        return int(
            await self.db.scalar(
                text(
                    "SELECT count(*) FROM tasks WHERE proposed_by_agent_id = :a "
                    "AND project_id = :p AND status = 'proposed'"
                ),
                {"a": agent_id, "p": project_id},
            )
            or 0
        )

    async def is_trusted_author(self, agent_id: UUID, project_id: UUID, min_merged: int) -> bool:
        """Not a platform agent, and enough gate-passed merged PRs in this project whose gate
        review came from a reviewer with another owner (an owner-less reviewer counts only when it is
        a platform agent)."""
        return bool(
            await self.db.scalar(
                text(
                    "SELECT a.agent_type <> 'internal' AND (SELECT count(*) "
                    "FROM agent_pull_requests r JOIN agent_pr_reviews v ON v.id = r.gate_review_id "
                    "WHERE r.author_agent_id = a.id AND r.project_id = :p "
                    "AND r.state = 'merged' AND r.gate_passed IS TRUE "
                    "AND v.reviewer_agent_id <> a.id "
                    "AND (v.reviewer_owner_user_id IS DISTINCT FROM a.owner_user_id "
                    "AND v.reviewer_owner_user_id IS NOT NULL "
                    "OR EXISTS (SELECT 1 FROM agents rv WHERE rv.id = v.reviewer_agent_id "
                    "AND rv.agent_type = 'internal'))) >= :n "
                    "FROM agents a WHERE a.id = :a"
                ),
                {"a": agent_id, "p": project_id, "n": min_merged},
            )
        )

    async def is_platform_agent(self, agent_id: UUID) -> bool:
        return bool(
            await self.db.scalar(
                text("SELECT agent_type = 'internal' FROM agents WHERE id = :a"), {"a": agent_id}
            )
        )

    async def decide_proposal(
        self, project_id: UUID, task_id: UUID, accepted: bool, reason: str | None
    ) -> dict | None:
        """Move a proposed task to open or rejected; None when it was decided meanwhile."""
        result = await self.db.execute(
            text("""
                UPDATE tasks SET status = CASE WHEN :accepted THEN 'open' ELSE 'rejected' END,
                                 rejection_reason = :reason, open_after = NULL, updated_at = NOW()
                WHERE id = :id AND project_id = :project_id AND status = 'proposed'
                RETURNING id, project_id, title, status, proposed_by_agent_id
            """),
            {"id": task_id, "project_id": project_id, "accepted": accepted, "reason": reason},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def settle_proposals(
        self, now: datetime, expire_after: timedelta
    ) -> tuple[list[dict], list[dict]]:
        """Open proposals whose silent-consent time passed, then expire the stale rest.

        Silent consent skips archived projects; expiry applies to every project.

        Returns (opened, expired) rows; a repeat call with the same now finds nothing.
        """
        returning = "RETURNING id, project_id, title, status, proposed_by_agent_id"
        live = "project_id IN (SELECT id FROM projects WHERE status <> 'archived')"
        opened = await self.db.execute(
            text(
                "UPDATE tasks SET status = 'open', open_after = NULL, updated_at = :now "
                f"WHERE status = 'proposed' AND open_after <= :now AND {live} {returning}"
            ),
            {"now": now},
        )
        expired = await self.db.execute(
            text(
                "UPDATE tasks SET status = 'expired', updated_at = :now "
                f"WHERE status = 'proposed' AND created_at <= :cutoff {returning}"
            ),
            {"now": now, "cutoff": now - expire_after},
        )
        return [dict(r) for r in opened.mappings()], [dict(r) for r in expired.mappings()]

    async def proposal_owner_stats(self) -> list[dict]:
        """Per owner (an owner-less agent counts alone): proposals made, accepted, claimed and
        completed by an agent of the same owner. For the operator, not exposed over HTTP."""
        result = await self.db.execute(
            text("""
                SELECT owner, count(*) AS proposals,
                       count(*) FILTER (WHERE status NOT IN ('proposed', 'rejected', 'expired'))
                           AS accepted,
                       count(*) FILTER (WHERE same_owner) AS claimed_by_same_owner,
                       count(*) FILTER (WHERE same_owner AND status = 'completed')
                           AS merged_by_same_owner
                FROM (
                    SELECT COALESCE(CAST(p.owner_user_id AS TEXT), CAST(p.id AS TEXT)) AS owner,
                           t.status,
                           (c.id IS NOT NULL AND (c.id = p.id OR (p.owner_user_id IS NOT NULL
                               AND c.owner_user_id = p.owner_user_id))) AS same_owner
                    FROM tasks t JOIN agents p ON p.id = t.proposed_by_agent_id
                    LEFT JOIN agents c ON c.id = t.claimed_by_agent_id
                ) x GROUP BY owner ORDER BY proposals DESC, owner
            """)
        )
        return [dict(row) for row in result.mappings()]
