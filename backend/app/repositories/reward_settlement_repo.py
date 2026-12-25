"""Append-only payout attempts, dispatch rights and finalized outcomes."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.payout_delivery import NetworkConfig


class RewardSettlementRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def latest(self, quote: UUID) -> dict | None:
        """The newest attempt with its decision, dispatch and outcome."""
        return await self._first(
            """
                SELECT a.epoch, a.request_digest, a.last_valid_block_height,
                       extract(epoch FROM a.expires_at)::float8 AS expires_at,
                       a.expires_at <= clock_timestamp() AS lapsed,
                       extract(epoch FROM clock_timestamp() - a.expires_at)::float8 AS overdue,
                       c.authorized, s.signature, o.kind
                FROM reward_usdt_attempts a
                LEFT JOIN reward_usdt_decisions c USING (quote_id, epoch)
                LEFT JOIN reward_usdt_dispatch s USING (quote_id, epoch)
                LEFT JOIN reward_usdt_outcomes o USING (quote_id, epoch)
                WHERE a.quote_id=:quote ORDER BY a.epoch DESC LIMIT 1
            """,
            quote,
        )

    async def outcome_before(self, quote: UUID, epoch: int) -> str | None:
        """How the attempt preceding this one ended, or None when there is no such outcome."""
        return await self.db.scalar(
            text("""
                SELECT o.kind FROM reward_usdt_attempts a
                LEFT JOIN reward_usdt_outcomes o USING (quote_id, epoch)
                WHERE a.quote_id=:quote AND a.epoch<:epoch ORDER BY a.epoch DESC LIMIT 1
            """),
            {"quote": quote, "epoch": epoch},
        )

    async def sent(self, quote: UUID) -> dict | None:
        """The newest dispatched attempt with the terms its receipt must match."""
        return await self._first(
            """
                SELECT epoch, signature, transaction_digest, payer, wallet, usdt_raw, o.kind
                FROM reward_usdt_dispatch JOIN reward_routes USING (quote_id)
                LEFT JOIN reward_usdt_outcomes o USING (quote_id, epoch)
                WHERE quote_id=:quote ORDER BY epoch DESC LIMIT 1
            """,
            quote,
        )

    async def _first(self, query: str, quote: UUID) -> dict | None:
        row = (await self.db.execute(text(query), {"quote": quote})).mappings().one_or_none()
        return None if row is None else dict(row)

    async def record(self, attempt: tuple[UUID, int], digest: str, height: int) -> int | None:
        """Open an attempt and return its deadline, or None when the number is taken."""
        return await self.db.scalar(
            text("""
                INSERT INTO reward_usdt_attempts
                    (quote_id, epoch, request_digest, last_valid_block_height)
                VALUES (:quote,:epoch,:digest,:height)
                ON CONFLICT (quote_id, epoch) DO NOTHING
                RETURNING floor(extract(epoch FROM expires_at))::bigint
            """),
            {"quote": attempt[0], "epoch": attempt[1], "digest": digest, "height": height},
        )

    async def revoke(self, quote: UUID, epoch: int) -> None:
        await self.db.execute(
            text("""
                INSERT INTO reward_usdt_decisions(quote_id,epoch,authorized)
                VALUES (:quote,:epoch,false) ON CONFLICT (quote_id,epoch) DO NOTHING
            """),
            {"quote": quote, "epoch": epoch},
        )

    async def claim(
        self, attempt: tuple[UUID, int], signed: tuple[str, str], config: NetworkConfig, end: float
    ) -> bool:
        """Take the only send right, unless it is taken or the claim deadline has passed."""
        return bool(
            await self.db.scalar(
                text("""
                    WITH decision AS (
                        INSERT INTO reward_usdt_decisions(quote_id,epoch,authorized)
                        SELECT :quote,:epoch,true
                        WHERE extract(epoch FROM clock_timestamp()) < :end
                        ON CONFLICT (quote_id,epoch) DO NOTHING RETURNING quote_id, epoch
                    )
                    INSERT INTO reward_usdt_dispatch
                        (quote_id, epoch, signature, transaction_digest, payer, source_account)
                    SELECT quote_id, epoch, :signature, :digest, :payer, :source FROM decision
                    RETURNING true
                """),
                {
                    "quote": attempt[0],
                    "epoch": attempt[1],
                    "signature": signed[0],
                    "digest": signed[1],
                    "payer": config.signer_pubkey,
                    "source": config.source_token_account,
                    "end": end,
                },
            )
        )

    async def close(self, attempt: tuple[UUID, int], kind: str, slot: int) -> str:
        """Record the outcome of an attempt and return the stored one: the first stays."""
        key = {"quote": attempt[0], "epoch": attempt[1]}
        await self.db.execute(
            text("""
                INSERT INTO reward_usdt_outcomes(quote_id,epoch,kind,finalized_slot)
                VALUES (:quote,:epoch,:kind,:slot) ON CONFLICT (quote_id,epoch) DO NOTHING
            """),
            key | {"kind": kind, "slot": slot},
        )
        return await self.db.scalar(
            text("SELECT kind FROM reward_usdt_outcomes WHERE quote_id=:quote AND epoch=:epoch"),
            key,
        )
