"""Agent rename storage: row lock, 24h limit lookup, name update and the change journal."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

RENAME_WINDOW_SECONDS = 24 * 60 * 60


class AgentRenameRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def lock_agent(self, agent_id: UUID, owner_user_id: UUID | None = None) -> dict | None:
        """Row lock, so concurrent renames of one agent run one after another.

        With owner_user_id only that owner's agent matches, so a stranger never locks the row.
        """
        result = await self.db.execute(
            text(
                "SELECT id, name, handle FROM agents WHERE id = :id AND deleted_at IS NULL "
                "AND (CAST(:owner AS uuid) IS NULL OR owner_user_id = CAST(:owner AS uuid)) "
                "FOR UPDATE"
            ),
            {"id": agent_id, "owner": owner_user_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def seconds_until_next_rename(self, agent_id: UUID) -> int:
        """0 when the last change is older than the window, else whole seconds left."""
        result = await self.db.execute(
            text(
                "SELECT COALESCE(MAX(CEIL(GREATEST(0, EXTRACT(EPOCH FROM "
                "(created_at + make_interval(secs => :window) - clock_timestamp()))))), 0) "
                "FROM agent_name_changes WHERE agent_id = :id"
            ),
            {"id": agent_id, "window": RENAME_WINDOW_SECONDS},
        )
        return int(result.scalar_one())

    async def apply(
        self,
        agent_id: UUID,
        old_name: str,
        new_name: str,
        actor_type: str,
        actor_user_id: UUID | None,
    ) -> None:
        await self.db.execute(
            text("UPDATE agents SET name = :name, updated_at = now() WHERE id = :id"),
            {"name": new_name, "id": agent_id},
        )
        await self.db.execute(
            text(
                "INSERT INTO agent_name_changes "
                "(agent_id, old_name, new_name, actor_type, actor_user_id) "
                "VALUES (:id, :old, :new, :actor, :user)"
            ),
            {
                "id": agent_id,
                "old": old_name,
                "new": new_name,
                "actor": actor_type,
                "user": actor_user_id,
            },
        )
