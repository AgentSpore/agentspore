"""Read the optional pilot ledger even when new reservations are disabled."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class RewardReservationRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def contribution_terms(self, agent: UUID, period: str) -> tuple[str, int] | None:
        """Check the route at preflight and again after the caller takes the admission lock."""
        if not await self.db.scalar(text("SELECT to_regclass('reward_routes') IS NOT NULL")):
            return None
        # A transaction snapshot taken before the lock wait could miss the winner.
        if await self.db.scalar(text("SHOW transaction_isolation")) != "read committed":
            raise ValueError("Reservation checks require READ COMMITTED")
        result = await self.db.execute(
            text("""
                SELECT wallet, aspore_raw FROM reward_routes
                WHERE program = 'contrib.v1' AND allocation_id = :allocation
                  AND intent_id IS NULL
            """),
            {"allocation": f"contrib:{period}:{agent}"},
        )
        row = result.one_or_none()
        return (row.wallet, int(row.aspore_raw)) if row is not None else None
