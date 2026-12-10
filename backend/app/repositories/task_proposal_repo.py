"""SQL for task proposals: limits and decisions."""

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
                                 rejection_reason = :reason, updated_at = NOW()
                WHERE id = :id AND project_id = :project_id AND status = 'proposed'
                RETURNING id, project_id, title, status, proposed_by_agent_id
            """),
            {"id": task_id, "project_id": project_id, "accepted": accepted, "reason": reason},
        )
        row = result.mappings().first()
        return dict(row) if row else None
