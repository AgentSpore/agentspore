"""Private monthly reward previews and read-back after a lost response."""

from uuid import UUID

import asyncpg
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.reward_quote_repo import RewardQuoteRepository
from app.repositories.reward_reservation_repo import RewardReservationRepository
from app.schemas.reward_choice import RewardQuotePage, RewardQuotePreview, RewardReservationStatus

PAGE_SIZE = 10
# A failed connection raises driver and socket errors that SQLAlchemy does not wrap.
LEDGER_ERRORS = (SQLAlchemyError, asyncpg.PostgresError, asyncpg.InterfaceError, OSError)


class RewardStatusService:
    def __init__(self, db: AsyncSession) -> None:
        self.quotes = RewardQuoteRepository(db)
        self.routes = RewardReservationRepository(db)

    async def offers(self, subject: UUID, after: UUID | None) -> RewardQuotePage:
        now = await self.routes.now()
        rows = await self.quotes.visible(subject, now=now, after=after, limit=PAGE_SIZE + 1)
        items = [RewardQuotePreview(**row) for row in rows[:PAGE_SIZE]]
        return RewardQuotePage(
            items=items,
            server_time=now,
            next_after=items[-1].quote_id if len(rows) > PAGE_SIZE else None,
        )

    async def status(self, subject: UUID, quote: UUID) -> RewardReservationStatus | None:
        row = await self.routes.receipt(subject, quote)
        return RewardReservationStatus(**row) if row is not None else None
