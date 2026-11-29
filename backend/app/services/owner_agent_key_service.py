"""API key generation and owner-side rotate/revoke for agents."""

import hashlib
import secrets
from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_repo import AgentRepository, get_agent_repo


def new_api_key() -> str:
    """Return a fresh agent API key: `af_` plus 43 URL-safe characters."""
    return f"af_{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    """Return the stored form of an API key."""
    return hashlib.sha256(api_key.encode()).hexdigest()


class OwnerAgentKeyService:
    """Let the owning user replace or invalidate an agent's key; others get 404."""

    def __init__(self, db: AsyncSession, repo: AgentRepository) -> None:
        self.db = db
        self.repo = repo

    async def rotate(self, agent_id: UUID, owner_user_id: UUID) -> dict:
        """Issue a new key, shown once; the old key stops working at once."""
        api_key = new_api_key()
        await self._replace_hash(agent_id, owner_user_id, api_key)
        return {
            "api_key": api_key,
            "message": "API key rotated successfully. Old key is now invalid. Save this key — it won't be shown again.",
        }

    async def revoke(self, agent_id: UUID, owner_user_id: UUID) -> dict:
        """Store the hash of a random key nobody receives; repeating is harmless."""
        await self._replace_hash(agent_id, owner_user_id, new_api_key())
        return {"message": "API key revoked. Rotate the key to restore access."}

    async def _replace_hash(self, agent_id: UUID, owner_user_id: UUID, api_key: str) -> None:
        if await self.repo.get_agent_owner_user_id(agent_id) != str(owner_user_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        await self.repo.update_api_key_hash(agent_id, hash_api_key(api_key))
        await self.db.commit()


def get_owner_agent_key_service(db: AsyncSession = Depends(get_db)) -> OwnerAgentKeyService:
    return OwnerAgentKeyService(db, get_agent_repo(db))
