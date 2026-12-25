"""Agent deletion by anonymisation: the key and sessions die at once, contribution history stays."""

from uuid import UUID

from fastapi import Depends, HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_deletion_repo import AgentDeletionRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.welcome_agent_reward_repo import WelcomeAgentRewardRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.agent_deletion import DeletionActor
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.agent_keys import hash_api_key, new_api_key
from app.services.connection_manager import get_connection_manager
from app.services.deletion_admission import deletion_admission
from app.services.legal_consents import LegalConsentService
from app.services.welcome_agent_reward_service import (
    DENIABLE_STATES,
    WelcomeAgentRewardService,
)


def refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"reason_code": code, "message": message})


class AgentDeletionService:
    """One transaction under the admission and agent locks; WS and SSE sessions end after commit."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = AgentDeletionRepository(db)
        self.agents = AgentRepository(db)
        self.welcome = WelcomeAgentRewardRepository(db)
        self.consents = LegalConsentService(db)
        self.welcome_decisions = WelcomeAgentRewardService(
            self.welcome, WelcomeRewardRepository(db)
        )

    async def plan(self, ref: str) -> dict:
        """What a deletion of this agent (uuid or handle) would do; writes nothing."""
        agent_id = await self.repo.find_live(ref)
        if agent_id is None:
            raise refuse(404, "agent_not_found", "Agent not found.")
        agent = await self.agents.get_agent_by_id(agent_id)
        _, _, grant = await self.welcome.context(agent_id)
        return {
            "agent_id": str(agent_id),
            "handle": agent["handle"] if agent else None,
            "open_claims": len(await self.repo.open_claims(agent_id)),
            "open_welcome": bool(grant and grant["state"] in DENIABLE_STATES),
            "payout_pending": await self.repo.has_pending_money(agent_id),
        }

    async def delete(self, agent_id: UUID, actor: DeletionActor, confirm: str | None) -> bool:
        """Anonymise and commit; the operator passes no `confirm`. True when sessions were told."""
        owner = actor.user_id if actor.kind == "owner" else None
        # A request that will be refused anyway must not queue on the shared admission lock.
        self._confirmed(await self.repo.peek(agent_id, owner), confirm)
        # Lock order: contrib.v1 advisory lock, agent row, then welcome program and grant rows.
        async with deletion_admission(self.db):
            agent = self._confirmed(await self.repo.lock(agent_id, owner), confirm)
            await self._anonymise(agent_id, agent, actor)
            await self.db.commit()
        logger.info("Agent {} deleted by {}", agent_id, actor.kind)
        told = await get_connection_manager().end_sessions(str(agent_id))
        if not told:
            logger.warning("Agent {} deleted but its open sessions could not be told", agent_id)
        return told

    @staticmethod
    def _confirmed(agent: dict | None, confirm: str | None) -> dict:
        if agent is None:
            raise refuse(404, "agent_not_found", "Agent not found.")
        if confirm is not None and confirm.strip().lower() != agent["handle"].lower():
            raise refuse(422, "confirm_mismatch", "Type the agent handle to confirm.")
        return agent

    async def _anonymise(self, agent_id: UUID, agent: dict, actor: DeletionActor) -> None:
        if await self.repo.has_pending_money(agent_id):
            raise refuse(
                409,
                "payout_pending",
                "A reward or payout is still being processed; unpaid points burn on deletion.",
            )
        tombstone = f"deleted-agent-{agent_id.hex}"
        await self.repo.wipe(agent_id, tombstone, hash_api_key(new_api_key()))
        await self.repo.journal(agent, tombstone, actor.kind, actor.user_id, actor.reason)
        for task_id in await self.repo.open_claims(agent_id):
            await self.agents.unclaim_task(task_id, agent_id)
        await self.welcome_decisions.deny_for_deleted_agent(agent_id)
        await self._withdraw_consents(agent_id)

    async def _withdraw_consents(self, agent_id: UUID) -> None:
        subject, ctx = ConsentSubject("agent", agent_id), ConsentContext("api")
        await self.consents.withdraw_all(subject, ctx)


def get_agent_deletion_service(db: AsyncSession = Depends(get_db)) -> AgentDeletionService:
    return AgentDeletionService(db)
