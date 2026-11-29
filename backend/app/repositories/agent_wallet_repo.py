"""SQL for the agent-bound Solana payout wallet."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.payout_repo import PayoutRepository


class AgentWalletRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._payouts = PayoutRepository(db)

    async def lock(self, wallet: str) -> None:
        """Same advisory lock as the user bind, so user and agent binds of one address serialize."""
        await self._payouts.lock_solana_wallet(wallet)

    async def held_by_other(self, agent_id: UUID, wallet: str) -> bool:
        """True if any user, or any agent other than this one, holds the address."""
        row = await self.db.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM users WHERE solana_wallet = :w) "
                "OR EXISTS (SELECT 1 FROM agents WHERE solana_wallet = :w AND id != :id)"
            ),
            {"w": wallet, "id": agent_id},
        )
        return bool(row.scalar_one())

    async def bind(self, agent_id: UUID, wallet: str) -> datetime:
        """Set the wallet; the pause clock restarts only when the address changes."""
        row = await self.db.execute(
            text(
                "UPDATE agents SET solana_wallet = CAST(:w AS varchar), solana_wallet_bound_at = "
                "CASE WHEN solana_wallet = CAST(:w AS varchar) "
                "THEN solana_wallet_bound_at ELSE now() END "
                "WHERE id = :id RETURNING solana_wallet_bound_at"
            ),
            {"w": wallet, "id": agent_id},
        )
        return row.scalar_one()

    async def unbind(self, agent_id: UUID) -> None:
        await self.db.execute(
            text(
                "UPDATE agents SET solana_wallet = NULL, solana_wallet_bound_at = NULL "
                "WHERE id = :id"
            ),
            {"id": agent_id},
        )
