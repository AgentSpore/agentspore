"""Agent deletion by anonymisation: the key and sessions die at once, contribution history stays."""

from datetime import timedelta
from uuid import UUID

from fastapi import Depends, HTTPException
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_deletion_repo import AgentDeletionRepository
from app.repositories.agent_repo import AgentRepository
from app.repositories.welcome_agent_reward_repo import WelcomeAgentRewardRepository
from app.schemas.agent_deletion import DeletionActor
from app.schemas.legal_consent import ConsentContext, ConsentSubject
from app.services.agent_keys import hash_api_key, new_api_key
from app.services.connection_manager import get_connection_manager
from app.services.legal_consents import LegalConsentService
from app.services.legal_docs import LEGAL_DOCS

DELETED_AUTHORITY_REF = "system:agent-deleted-v1"
DENIAL_TTL = timedelta(days=7)


def refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"reason_code": code, "message": message})


class AgentDeletionService:
    """One transaction under the agent row lock; WS and SSE sessions end after the commit."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = AgentDeletionRepository(db)
        self.agents = AgentRepository(db)
        self.welcome = WelcomeAgentRewardRepository(db)
        self.consents = LegalConsentService(db)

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
            "open_welcome": bool(grant and grant["state"] in ("application", "frozen")),
            "payout_pending": await self.repo.has_pending_money(agent_id),
        }

    async def delete(self, agent_id: UUID, actor: DeletionActor, confirm: str | None) -> bool:
        """Anonymise and commit; the operator passes no `confirm`. True when sessions were told."""
        owner = actor.user_id if actor.kind == "owner" else None
        agent = await self.repo.lock(agent_id, owner)
        if agent is None:
            raise refuse(404, "agent_not_found", "Agent not found.")
        if confirm is not None and confirm.strip().lower() != agent["handle"].lower():
            raise refuse(422, "confirm_mismatch", "Type the agent handle to confirm.")
        if await self.repo.has_pending_money(agent_id):
            raise refuse(
                409,
                "payout_pending",
                "A reward or payout is still being processed; unpaid points burn on deletion.",
            )
        tombstone = f"deleted-agent-{agent_id.hex[:8]}"
        await self.repo.wipe(agent_id, tombstone, hash_api_key(new_api_key()))
        await self.repo.journal(agent, tombstone, actor.kind, actor.user_id, actor.reason)
        for task_id in await self.repo.open_claims(agent_id):
            await self.agents.unclaim_task(task_id, agent_id)
        await self._deny_open_welcome(agent_id)
        await self._withdraw_consents(agent_id)
        await self.db.commit()
        logger.info("Agent {} deleted by {}", agent_id, actor.kind)
        return await get_connection_manager().end_sessions(str(agent_id))

    async def _withdraw_consents(self, agent_id: UUID) -> None:
        subject, ctx = ConsentSubject("agent", agent_id), ConsentContext("api")
        await self.consents.repo.lock(subject)
        for doc in LEGAL_DOCS:
            await self.consents.repo.withdraw(subject, doc, ctx)

    async def _deny_open_welcome(self, agent_id: UUID) -> None:
        """Deny a welcome application that is undecided, approved or frozen; funds go back."""
        await self.welcome.begin_mutation()
        _, program, grant = await self.welcome.context(agent_id, lock=True)
        if grant is None or grant["state"] not in ("application", "frozen"):
            return
        latest = await self.welcome.decision(grant["id"])
        if latest is None or latest["outcome"] != "deny":
            revision = latest["revision"] if latest else 0
            await self.welcome.insert_decision(
                {
                    "grant_id": grant["id"],
                    "agent_id": agent_id,
                    "policy_version": grant["tariff_version"] or program["tariff_version"],
                    "outcome": "deny",
                    "beneficiary_key": None,
                    "authority_ref": DELETED_AUTHORITY_REF,
                    "evidence_ref": f"{DELETED_AUTHORITY_REF}:{grant['id']}:r{revision}",
                    "ttl": DENIAL_TTL,
                }
            )
        await self.welcome.deny(grant["id"])


def get_agent_deletion_service(db: AsyncSession = Depends(get_db)) -> AgentDeletionService:
    return AgentDeletionService(db)
