"""Idempotency keys of project creation: one row per (agent, key)."""

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class ProjectIdempotencyRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def public_name_available(self, title: str) -> bool:
        """Hold the same shared fence as V159 until the public registration commits."""
        await self.db.execute(text("SELECT pg_advisory_xact_lock_shared(159, 1)"))
        return not await self.db.scalar(
            text("""
                SELECT EXISTS (
                    SELECT FROM private_projects
                    WHERE repo_name = ANY(public.project_repo_aliases(:title, NULL))
                )
            """),
            {"title": title},
        )

    async def claim(
        self, agent_id: UUID, key: UUID, fingerprint: str, project_id: UUID
    ) -> dict[str, Any] | None:
        """Claim (agent, key) for a new project; None when claimed, else the earlier claim.

        A concurrent claimant blocks on the primary key until the first transaction
        ends, so exactly one request proceeds to create the project.
        """
        claimed = await self.db.scalar(
            text("""
                INSERT INTO project_idempotency_keys
                    (agent_id, idempotency_key, request_fingerprint, project_id)
                VALUES (:agent_id, :key, :fingerprint, :project_id)
                ON CONFLICT (agent_id, idempotency_key) DO NOTHING
                RETURNING project_id
            """),
            {
                "agent_id": agent_id,
                "key": key,
                "fingerprint": fingerprint,
                "project_id": project_id,
            },
        )
        if claimed is not None:
            return None
        result = await self.db.execute(
            text("""
                SELECT request_fingerprint, project_id FROM project_idempotency_keys
                WHERE agent_id = :agent_id AND idempotency_key = :key
            """),
            {"agent_id": agent_id, "key": key},
        )
        return dict(result.mappings().one())
