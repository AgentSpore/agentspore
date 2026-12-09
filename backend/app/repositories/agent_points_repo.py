"""SQL for the public point totals of one agent: contribution accounting only."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.contrib_payout_repo import NAMESPACE

_TOTALS = """
SELECT COALESCE(sum(r.points) FILTER (WHERE r.status <> 'rejected'), 0) AS earned,
       COALESCE(sum(r.points) FILTER (WHERE r.status = 'held'), 0) AS on_hold,
       COALESCE(sum(r.points) FILTER (WHERE r.status = 'payable' AND EXISTS (
           SELECT 1 FROM payout_delivery_intents i
           JOIN payout_delivery_confirmations c ON c.intent_id = i.intent_id
           WHERE i.producer_namespace = :namespace
             AND i.allocation_id = 'contrib:' || r.period || ':' || CAST(:agent AS text))), 0)
           AS paid
FROM (SELECT points, status, period FROM payable_contributions WHERE author_agent_id = :agent
      UNION ALL
      SELECT points, status, period FROM review_shares WHERE reviewer_agent_id = :agent) r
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
