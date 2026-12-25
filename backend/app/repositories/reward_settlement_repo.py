"""Append-only dispatch rights and finalized settlement evidence."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.payout_delivery import NetworkConfig


class RewardSettlementRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def claim(
        self, quote: UUID, signature: str, digest: str, config: NetworkConfig, end: int
    ) -> bool:
        """Take the only send right, unless it is taken or the lease deadline has passed."""
        return bool(
            await self.db.scalar(
                text("""
                    INSERT INTO reward_usdt_dispatch
                        (quote_id, signature, transaction_digest, payer, source_account)
                    SELECT :quote,:signature,:digest,:payer,:source
                    WHERE extract(epoch FROM clock_timestamp()) < :end
                    ON CONFLICT DO NOTHING RETURNING true
                """),
                {
                    "quote": quote,
                    "signature": signature,
                    "digest": digest,
                    "payer": config.signer_pubkey,
                    "source": config.source_token_account,
                    "end": end,
                },
            )
        )

    async def attempt(self, quote: UUID) -> dict | None:
        result = await self.db.execute(
            text("""
                SELECT signature, transaction_digest, payer, source_account, wallet, usdt_raw,
                       finalized_slot
                FROM reward_usdt_dispatch JOIN reward_routes USING (quote_id)
                LEFT JOIN reward_usdt_settlements USING (quote_id)
                WHERE quote_id=:quote
            """),
            {"quote": quote},
        )
        row = result.mappings().one_or_none()
        return None if row is None else dict(row)

    async def settle(self, quote: UUID, slot: int) -> None:
        await self.db.execute(
            text("""
                INSERT INTO reward_usdt_settlements(quote_id,finalized_slot)
                VALUES (:quote,:slot) ON CONFLICT (quote_id) DO NOTHING
            """),
            {"quote": quote, "slot": slot},
        )
