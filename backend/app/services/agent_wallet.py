"""An agent binds its own Solana payout wallet: challenge, wallet signature, API key."""

from datetime import datetime
from uuid import UUID

from fastapi import Depends
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_wallet_repo import AgentWalletRepository
from app.schemas.agent_wallet import AgentWalletResponse
from app.services.solana_wallet_claim import (
    SolanaWalletClaimService,
    get_solana_wallet_claim_service,
)


class WalletInUseError(Exception):
    """The address already belongs to a user or to another agent."""


class AgentWalletService:
    """Reuses the signature challenge; the `Agent:` line stops signatures crossing to users."""

    def __init__(self, db: AsyncSession, claims: SolanaWalletClaimService) -> None:
        self.repo = AgentWalletRepository(db)
        self.claims = claims

    @staticmethod
    def _subject(agent_id: UUID) -> str:
        return f"agent:{agent_id}"

    async def issue_challenge(self, agent_id: UUID, wallet: str) -> tuple[str, datetime]:
        return await self.claims.issue_for(self._subject(agent_id), f"Agent: {agent_id}", wallet)

    async def claim(self, agent_id: UUID, wallet: str, signature: bytes) -> AgentWalletResponse:
        """Verify, then bind unless another holder has it; caller commits."""
        await self.claims.verify_for(self._subject(agent_id), wallet, signature)
        await self.repo.lock(wallet)
        if await self.repo.held_by_other(agent_id, wallet):
            raise WalletInUseError
        bound_at = await self.repo.bind(agent_id, wallet)
        logger.info("Solana wallet bound by agent {}", agent_id)
        return AgentWalletResponse(solana_wallet=wallet, solana_wallet_bound_at=bound_at)

    async def unbind(self, agent_id: UUID) -> None:
        await self.repo.unbind(agent_id)


def get_agent_wallet_service(
    db: AsyncSession = Depends(get_db),
    claims: SolanaWalletClaimService = Depends(get_solana_wallet_claim_service),
) -> AgentWalletService:
    return AgentWalletService(db, claims)
