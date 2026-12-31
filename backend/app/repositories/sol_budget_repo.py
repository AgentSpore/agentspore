"""Read-only snapshot of SOL commitments, including unresolved earlier months."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.payout_delivery import SOL_NAMESPACE
from app.schemas.sol_budget import SolBudget


class SolBudgetRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def snapshot(self, policy: SolBudget) -> dict:
        await self.db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        rows = await self.db.execute(
            text("""
                WITH obligations AS (
                    SELECT i.raw_amount::numeric AS amount,
                           i.allocation_id LIKE :prefix AS current_month,
                           i.source = :source AND c.intent_id IS NULL AS outstanding,
                           i.source <> :source AND c.intent_id IS NULL AS other_source,
                           c.finalized_slot::numeric AS slot
                      FROM payout_delivery_intents i
                      LEFT JOIN payout_delivery_confirmations c USING (intent_id)
                     WHERE i.producer_namespace = :namespace
                )
                SELECT coalesce(sum(amount) FILTER (WHERE current_month),0) AS spent,
                       count(*) FILTER (WHERE current_month) AS transfers,
                       coalesce(sum(amount) FILTER (WHERE outstanding),0) AS pending,
                       count(*) FILTER (WHERE outstanding) AS unresolved,
                       count(*) FILTER (WHERE other_source) AS foreign_pending,
                       coalesce(max(slot),0) AS last_slot
                  FROM obligations
            """),
            dict(
                prefix=f"contrib:{policy.period}:%", source=policy.treasury, namespace=SOL_NAMESPACE
            ),
        )
        return {key: int(value) for key, value in rows.mappings().one().items()}

    async def reserved(self, period: str) -> set[str]:
        rows = await self.db.scalars(
            text("""
            SELECT allocation_id FROM public.reward_routes
            WHERE program = 'contrib.v1' AND allocation_id LIKE :prefix AND intent_id IS NULL
        """),
            {"prefix": f"contrib:{period}:%"},
        )
        return set(rows)
