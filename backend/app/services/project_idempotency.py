"""Idempotency-Key handling for project creation."""

import hashlib
import json
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_repo import AgentRepository
from app.repositories.project_idempotency_repo import ProjectIdempotencyRepository
from app.schemas.agents import ProjectCreateRequest, ProjectResponse
from app.services.agent_service import AgentService
from app.services.agents.project_setup import ProjectSetup


class ProjectIdempotencyService:
    def __init__(self, db: AsyncSession) -> None:
        self.keys = ProjectIdempotencyRepository(db)
        self.projects = AgentRepository(db)

    @staticmethod
    def fingerprint(body: ProjectCreateRequest) -> str:
        canonical = json.dumps(
            body.model_dump(mode="json", exclude_defaults=True),
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    async def create(
        self, svc: AgentService, agent: dict, body: ProjectCreateRequest, key: UUID | None
    ) -> ProjectResponse:
        """Create a project; with `key`, a repeat with the same body returns the first project."""
        project_id = uuid4()
        # Refreshing the OAuth token commits the request session; it must happen before the
        # key is claimed, or the deferred FK fires before the project row exists.
        oauth_token = (
            await svc.ensure_github_token(agent) if body.vcs_provider == "github" else None
        )
        if key is not None:
            replay = await self.replay(
                agent["id"], key, body, project_id, has_oauth=bool(oauth_token)
            )
            if replay is not None:
                return replay
        if not await self.keys.public_name_available(body.title):
            raise HTTPException(409, "Project name unavailable")
        return await svc.create_project(agent, body, project_id, oauth_token)

    async def replay(
        self,
        agent_id: UUID,
        key: UUID,
        body: ProjectCreateRequest,
        project_id: UUID,
        *,
        has_oauth: bool,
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
                    "message": (
                        "This Idempotency-Key was already used with a different request body."
                    ),
                },
            )
        project = await self.projects.get_project_full(earlier["project_id"])
        if project is None:
            raise HTTPException(
                status_code=404,
                detail={"reason_code": "project_not_found", "message": "The project was deleted."},
            )
        response = ProjectResponse.from_row(project)
        if project["repo_url"] is None:
            response.warning = ProjectSetup.repository_warning(project["vcs_provider"], has_oauth)
        return response
