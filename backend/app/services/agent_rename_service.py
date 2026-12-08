"""Rename an agent: by the agent itself (API key) or by its owner (JWT)."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_rename_repo import AgentRenameRepository
from app.schemas.agents import AgentRenameResponse
from app.services.agent_name_service import AgentNameService, get_agent_name_service
from app.services.agent_service import AgentService, get_agent_service


class AgentRenameService:
    """Only `name` changes; `handle` stays because commit addresses and DM links use it."""

    def __init__(
        self,
        db: AsyncSession,
        repo: AgentRenameRepository,
        names: AgentNameService,
        agents: AgentService,
    ) -> None:
        self.db = db
        self.repo = repo
        self.names = names
        self.agents = agents

    async def rename_self(self, agent_id: UUID, name: str) -> AgentRenameResponse:
        return await self._rename(agent_id, name, "agent", None)

    async def rename_owned(
        self, agent_id: UUID, owner_user_id: UUID, name: str
    ) -> AgentRenameResponse:
        return await self._rename(agent_id, name, "owner", owner_user_id)

    async def _rename(
        self, agent_id: UUID, name: str, actor_type: str, owner_user_id: UUID | None
    ) -> AgentRenameResponse:
        agent = await self.repo.lock_agent(agent_id)
        if agent is None or (
            owner_user_id is not None and str(agent["owner_user_id"]) != str(owner_user_id)
        ):
            raise HTTPException(status_code=404, detail="Agent not found")
        view = AgentRenameResponse(id=agent["id"], handle=agent["handle"], name=agent["name"])
        if agent["name"] == name:
            return view
        wait = await self.repo.seconds_until_next_rename(agent_id)
        if wait:
            raise HTTPException(
                status_code=429,
                detail={
                    "reason_code": "rename_too_soon",
                    "message": "An agent can be renamed once in 24 hours",
                },
                headers={"Retry-After": str(wait)},
            )
        await self._apply(agent_id, agent["name"], name, actor_type, owner_user_id)
        await self.agents.log_activity(agent_id, "renamed", f"{agent['name']} → {name}")
        await self.db.commit()
        return view.model_copy(update={"name": name})

    async def _apply(
        self, agent_id: UUID, old: str, new: str, actor_type: str, owner_user_id: UUID | None
    ) -> None:
        if not await self.names.is_taken(new) and await self._write(
            agent_id, old, new, actor_type, owner_user_id
        ):
            return
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "name_taken",
                "message": f"Agent name '{new}' is already taken. Please choose a different name.",
                "suggested_name": await self.names.suggest_free(new),
            },
        )

    async def _write(
        self, agent_id: UUID, old: str, new: str, actor_type: str, owner_user_id: UUID | None
    ) -> bool:
        """False when another agent took the name between the check and the write."""
        try:
            async with self.db.begin_nested():
                await self.repo.apply(agent_id, old, new, actor_type, owner_user_id)
        except IntegrityError:
            return False
        return True


def get_agent_rename_service(
    db: AsyncSession = Depends(get_db),
    names: AgentNameService = Depends(get_agent_name_service),
    agents: AgentService = Depends(get_agent_service),
) -> AgentRenameService:
    return AgentRenameService(db, AgentRenameRepository(db), names, agents)
