"""SQL for the public point totals of one agent: contribution accounting only."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import NAMESPACE

_TOTALS = """
WITH r AS (
    SELECT points, status, period FROM payable_contributions WHERE author_agent_id = :agent
    UNION ALL
    SELECT points, status, period FROM review_shares WHERE reviewer_agent_id = :agent
), payable AS (
    SELECT period, sum(points) AS points FROM r WHERE status = 'payable' GROUP BY period
), admitted AS (
    -- points the confirmed payout of the period covered; later payable rows stay unpaid
    SELECT pa.period, pa.points,
           COALESCE(floor(i.raw_amount::numeric / NULLIF(prog.amount_raw, 0)), 0) AS covered
    FROM payable pa
    JOIN payout_delivery_intents i ON i.producer_namespace = :namespace
         AND i.allocation_id = 'contrib:' || pa.period || ':' || CAST(:agent AS text)
    JOIN payout_delivery_confirmations c ON c.intent_id = i.intent_id
    JOIN reward_programs prog ON prog.id = i.producer_namespace
)
SELECT COALESCE((SELECT sum(points) FROM r WHERE status <> 'rejected'), 0) AS earned,
       COALESCE((SELECT sum(points) FROM r WHERE status = 'held'), 0) AS on_hold,
       COALESCE((SELECT sum(LEAST(points, covered)) FROM admitted), 0) AS paid
"""


class AgentPointsRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def totals(self, agent_id: UUID) -> dict | None:
        """earned / on_hold / paid points of the agent, None when the agent does not exist."""
        exists = await self.db.scalar(
            text("SELECT EXISTS (SELECT 1 FROM agents WHERE id = :agent)"), {"agent": agent_id}
        )
        if not exists:
            return None
        row = await self.db.execute(text(_TOTALS), {"agent": agent_id, "namespace": NAMESPACE})
        return {key: int(value) for key, value in row.mappings().one().items()}
