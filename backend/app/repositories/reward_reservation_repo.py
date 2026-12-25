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

    async def usdt_reserved(self, period: str, offer: RewardOffer) -> tuple[int, int, bool]:
        """Units the month holds for the recipient and for all; whether a bonus was ever granted."""
        result = await self.db.execute(
            # INVARIANT(usdt-pilot): the second check runs after the insert, so the offer's own
            # allocation stays out. One wallet or one owner, stored or current, is one recipient.
            text("""
                WITH own AS (SELECT owner_user_id FROM agents WHERE id = :subject),
                held AS (
                    SELECT usdt_raw, first_pr_bonus, allocation_id LIKE :month AS in_month,
                           coalesce(subject_id = :subject OR wallet = :wallet
                               OR owner_user_id = (SELECT owner_user_id FROM own)
                               OR subject_id IN (SELECT id FROM agents JOIN own
                                                 USING (owner_user_id)), false) AS mine
                    FROM reward_routes
                    WHERE program = 'contrib.v1' AND intent_id IS NULL AND allocation_id <> :own
                )
                SELECT coalesce(sum(usdt_raw) FILTER (WHERE in_month AND mine), 0),
                       coalesce(sum(usdt_raw) FILTER (WHERE in_month), 0),
                       coalesce(bool_or(first_pr_bonus AND mine), false)
                FROM held
            """),
            {
                "wallet": offer.wallet,
                "subject": offer.subject_id,
                "month": f"contrib:{period}:%",
                "own": offer.allocation_id,
            },
        )
        recipient, month, bonus_granted = result.one()
        return int(recipient), int(month), bonus_granted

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

    async def insert(self, offer: RewardOffer, proof: bytes, *, bonus: bool) -> bool:
        result = await self.db.scalar(
            text("""
                INSERT INTO reward_routes(program,allocation_id,wallet,subject_id,quote_id,
                    aspore_raw,usdt_raw,issued_at,expires_at,proof,first_pr_bonus,owner_user_id)
                SELECT program,allocation_id,wallet,subject_id,quote_id,
                       aspore_raw,usdt_raw,issued_at,expires_at,:proof,:bonus,
                       (SELECT owner_user_id FROM agents WHERE id=subject_id)
                FROM reward_quotes WHERE quote_id=:quote
                ON CONFLICT DO NOTHING RETURNING true
            """),
            {"quote": offer.quote_id, "proof": proof, "bonus": bonus},
        )
        return bool(result)

    async def settlement_installed(self) -> bool:
        """An older pilot ledger has reservations but no attempt tables."""
        return await self.db.scalar(text("SELECT to_regclass('reward_usdt_outcomes') IS NOT NULL"))

    async def receipt(self, subject: UUID, quote: UUID) -> dict | None:
        """Only the agent who reserved this exact monthly offer may read the receipt."""
        query = """
            SELECT usdt_raw::text AS raw_amount, 'reserved' AS status FROM reward_routes
            WHERE subject_id=:subject AND quote_id=:quote
              AND program='contrib.v1' AND intent_id IS NULL
        """
        if await self.settlement_installed():
            query = """
                SELECT usdt_raw::text AS raw_amount,
                       CASE WHEN o.kind IS NULL THEN 'reserved' ELSE 'settled' END AS status
                FROM reward_routes r
                LEFT JOIN reward_usdt_outcomes o
                    ON o.quote_id=r.quote_id AND o.kind='settled'
                WHERE subject_id=:subject AND r.quote_id=:quote
                  AND program='contrib.v1' AND intent_id IS NULL
            """
        result = await self.db.execute(text(query), {"subject": subject, "quote": quote})
        row = result.mappings().one_or_none()
        return dict(row) if row else None

    async def dispatched(self, quote: UUID) -> bool:
        """True while a sent attempt has no outcome, and for good once one has settled."""
        if not await self.settlement_installed():
            return False
        return await self.db.scalar(
            # INVARIANT(usdt-pilot): an open or settled transfer blocks another review.
            text("""
                SELECT EXISTS (
                    SELECT FROM reward_usdt_dispatch d
                    LEFT JOIN reward_usdt_outcomes o USING (quote_id, epoch)
                    WHERE d.quote_id=:quote AND coalesce(o.kind,'settled')='settled'
                )
            """),
            {"quote": quote},
        )

    async def funding_snapshot(self) -> tuple[int, int, int]:
        """One snapshot covers the pool, open holds and paid holds, excluding ASPORE intents."""
        query = """
            SELECT available, (SELECT coalesce(sum(usdt_raw),0)
                               FROM reward_routes WHERE intent_id IS NULL), 0
            FROM reward_usdt_pool
        """
        if await self.settlement_installed():
            query = """
                SELECT available, reserved, paid FROM reward_usdt_pool CROSS JOIN (
                    SELECT coalesce(sum(usdt_raw) FILTER (WHERE o.quote_id IS NULL),0) AS reserved,
                           coalesce(sum(usdt_raw) FILTER (WHERE o.quote_id IS NOT NULL),0) AS paid
                    FROM reward_routes r
                    LEFT JOIN reward_usdt_outcomes o
                        ON o.quote_id=r.quote_id AND o.kind='settled'
                    WHERE intent_id IS NULL
                ) totals
            """
        available, reserved, paid = (await self.db.execute(text(query))).one()
        return int(available), int(reserved), int(paid)

    async def last_settled_slot(self) -> int:
        """The newest slot of a settled transfer, or 0. Read it after the funding snapshot."""
        if not await self.settlement_installed():
            return 0
        query = "SELECT max(finalized_slot) FROM reward_usdt_outcomes WHERE kind='settled'"
        return await self.db.scalar(text(query)) or 0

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
