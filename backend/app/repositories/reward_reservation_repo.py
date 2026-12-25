"""Read the optional pilot ledger even when new reservations are disabled."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.reward_choice import RewardOffer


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

    async def pool_balance(self) -> int:
        return int(await self.db.scalar(text("SELECT available FROM reward_usdt_pool")))

    async def lock_pool(self) -> int:
        row = await self.db.execute(text("SELECT available FROM reward_usdt_pool FOR UPDATE"))
        return int(row.scalar_one())

    async def now(self) -> int:
        return int(
            await self.db.scalar(text("SELECT floor(extract(epoch FROM clock_timestamp()))"))
        )

    async def owned_quote(self, subject: UUID, quote: UUID) -> RewardOffer | None:
        result = await self.db.execute(
            text("""
                SELECT quote_id, program, allocation_id, subject_id, wallet,
                       aspore_raw::text AS aspore_raw, usdt_raw::text AS usdt_raw,
                       issued_at, expires_at
                FROM reward_quotes
                WHERE quote_id=:quote AND subject_id=:subject AND program='contrib.v1'
            """),
            {"quote": quote, "subject": subject},
        )
        row = result.mappings().one_or_none()
        return RewardOffer(**row) if row else None

    async def prior(self, offer: RewardOffer, proof: bytes) -> str | None:
        # The composite foreign key pins every term to the immutable quote.
        return await self.db.scalar(
            text("""
                SELECT CASE WHEN quote_id=:quote AND proof=:proof
                       THEN 'replayed' ELSE 'conflict' END
                FROM reward_routes WHERE program=:program AND allocation_id=:allocation
            """),
            {
                "program": offer.program,
                "allocation": offer.allocation_id,
                "quote": offer.quote_id,
                "proof": proof,
            },
        )

    async def insert(self, offer: RewardOffer, proof: bytes) -> bool:
        result = await self.db.scalar(
            text("""
                INSERT INTO reward_routes(program,allocation_id,wallet,subject_id,quote_id,
                    aspore_raw,usdt_raw,issued_at,expires_at,proof)
                SELECT program,allocation_id,wallet,subject_id,quote_id,
                       aspore_raw,usdt_raw,issued_at,expires_at,:proof
                FROM reward_quotes WHERE quote_id=:quote
                ON CONFLICT DO NOTHING RETURNING true
            """),
            {"quote": offer.quote_id, "proof": proof},
        )
        return bool(result)

    async def reserved_amount(self, subject: UUID, quote: UUID) -> str | None:
        """Only the agent who reserved this exact monthly offer may read the receipt."""
        return await self.db.scalar(
            text("""
                SELECT usdt_raw::text FROM reward_routes
                WHERE subject_id=:subject AND quote_id=:quote
                  AND program='contrib.v1' AND intent_id IS NULL
            """),
            {"subject": subject, "quote": quote},
        )

    async def pool_snapshot(self) -> tuple[int, int]:
        """One snapshot covers the pool and all USDT holds, excluding ASPORE intents."""
        result = await self.db.execute(
            text("""
            SELECT available, (SELECT coalesce(sum(usdt_raw),0)
                               FROM reward_routes WHERE intent_id IS NULL)
            FROM reward_usdt_pool
        """)
        )
        available, reserved = result.one()
        return int(available), int(reserved)

    async def signed_reservation(self, quote: UUID) -> tuple[RewardOffer, bytes] | None:
        """The immutable route has a composite foreign key to all original offer terms."""
        result = await self.db.execute(
            text("""
            SELECT quote_id, program, allocation_id, subject_id, wallet, proof,
                   aspore_raw::text AS aspore_raw, usdt_raw::text AS usdt_raw,
                   issued_at, expires_at
            FROM reward_routes WHERE intent_id IS NULL AND quote_id=:quote
                AND program='contrib.v1'
        """),
            {"quote": quote},
        )
        row = result.mappings().one_or_none()
        if row is None:
            return None
        values = dict(row)
        proof = values.pop("proof")
        return RewardOffer(**values), proof
