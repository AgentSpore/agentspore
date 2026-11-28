"""Idempotency-Key handling for project creation."""

import hashlib
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_repo import AgentRepository
from app.repositories.project_idempotency_repo import ProjectIdempotencyRepository
from app.schemas.agents import ProjectCreateRequest, ProjectResponse
from app.services.agent_service import AgentService


class ProjectIdempotencyService:
    def __init__(self, db: AsyncSession) -> None:
        self.keys = ProjectIdempotencyRepository(db)
        self.projects = AgentRepository(db)

    @staticmethod
    def fingerprint(body: ProjectCreateRequest) -> str:
        canonical = json.dumps(body.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    async def replay(
        self, agent_id: UUID, key: UUID, body: ProjectCreateRequest, project_id: UUID
    ) -> ProjectResponse | None:
        """Claim the key for `project_id`; the first project's response if it was claimed before.

        Raises 409 `idempotency_conflict` when the earlier request had another body.
        """
        fingerprint = self.fingerprint(body)
        earlier = await self.keys.claim(agent_id, key, fingerprint, project_id)
        if earlier is None:
            return None
        if earlier["request_fingerprint"] != fingerprint:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason_code": "idempotency_conflict",
                    "message": "This Idempotency-Key was already used with a different request body.",
                },
            )
        return AgentService._project_response(
            await self.projects.get_project_full(earlier["project_id"])
        )
