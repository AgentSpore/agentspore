"""Append-only accounting quotes in the disposable reward pilot."""

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.reward_choice import RewardOffer


class RewardQuoteRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def prior(self, offer: RewardOffer) -> str | None:
        """Check exact replay without returning the other record's terms."""
        return await self.db.scalar(
            text("""
                SELECT CASE WHEN program=:program AND allocation_id=:allocation_id
                    AND subject_id=:subject_id AND wallet=:wallet
                    AND aspore_raw::text=:aspore_raw AND usdt_raw::text=:usdt_raw
                    AND issued_at=:issued_at AND expires_at=:expires_at
                    THEN 'replayed' ELSE 'conflict' END
                FROM reward_quotes WHERE quote_id=:quote_id
            """),
            offer.model_dump(),
        )

    async def admitted(self, offer: RewardOffer) -> bool:
        return bool(
            await self.db.scalar(
                text("""
                    SELECT EXISTS (SELECT 1 FROM reward_routes
                        WHERE program=:program AND allocation_id=:allocation_id)
                """),
                {"program": offer.program, "allocation_id": offer.allocation_id},
            )
        )

    async def insert(self, offer: RewardOffer) -> str:
        try:
            async with self.db.begin_nested():
                saved = await self.db.scalar(
                    text("""
                    INSERT INTO reward_quotes(quote_id,program,allocation_id,subject_id,wallet,
                                              aspore_raw,usdt_raw,issued_at,expires_at)
                    VALUES (:quote_id,:program,:allocation_id,:subject_id,:wallet,
                            CAST(:aspore_raw AS text)::numeric,CAST(:usdt_raw AS text)::numeric,
                            :issued_at,:expires_at)
                    ON CONFLICT (quote_id) DO NOTHING RETURNING true
                """),
                    offer.model_dump(),
                )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "P5502":
                return "active"
            raise
        if saved:
            return "issued"
        return await self.prior(offer) or "conflict"
