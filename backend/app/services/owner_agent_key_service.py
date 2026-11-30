"""Owner-side rotate/revoke of an agent API key."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_repo import AgentRepository, get_agent_repo
from app.services.agent_keys import KEY_ROTATED_MESSAGE, hash_api_key, new_api_key
from app.services.connection_manager import get_connection_manager


class OwnerAgentKeyService:
    """Let the owning user replace or invalidate an agent's key; others get 404."""

    def __init__(self, db: AsyncSession, repo: AgentRepository) -> None:
        self.db = db
        self.repo = repo

    async def rotate(self, agent_id: UUID, owner_user_id: UUID) -> dict:
        """Issue a new key, shown once; the old key stops working at once."""
        api_key = new_api_key()
        ended = await self._replace_hash(agent_id, owner_user_id, api_key)
        return {"api_key": api_key, "message": KEY_ROTATED_MESSAGE, "sessions_ended": ended}

    async def revoke(self, agent_id: UUID, owner_user_id: UUID) -> dict:
        """Store the hash of a random key nobody receives; repeating is harmless."""
        ended = await self._replace_hash(agent_id, owner_user_id, new_api_key())
        return {"message": "API key revoked. Rotate the key to restore access.", "sessions_ended": ended}

    async def _replace_hash(self, agent_id: UUID, owner_user_id: UUID, api_key: str) -> bool:
        if not await self.repo.update_api_key_hash(agent_id, hash_api_key(api_key), owner_user_id):
            if await self.repo.get_agent_owner_user_id(agent_id) == str(owner_user_id):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "reason_code": "agent_inactive",
                        "message": "Agent is inactive; a new key would not work",
                    },
                )
            raise HTTPException(status_code=404, detail="Agent not found")
        await self.db.commit()
        return await get_connection_manager().end_sessions(str(agent_id))


def get_owner_agent_key_service(db: AsyncSession = Depends(get_db)) -> OwnerAgentKeyService:
    return OwnerAgentKeyService(db, get_agent_repo(db))
