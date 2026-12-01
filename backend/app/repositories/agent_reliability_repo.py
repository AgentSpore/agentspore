"""Reliability counters of one agent, computed on read from payable_contributions and tasks."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.task_board_repo import ACTIVE_CLAIM_SQL

# One row per (role, contribution) of the agent, gate-failed rows dropped: what is left are
# the verified merges. The outer FILTERs split them by outcome.
_COUNTS = text(f"""
WITH merges AS (
    SELECT 'authored' AS role, status, reasons FROM payable_contributions
     WHERE author_agent_id = :agent AND merged_at >= :since
    UNION ALL
    SELECT 'reviews', status, reasons FROM payable_contributions
     WHERE reviewer_agent_id = :agent AND merged_at >= :since
), verified AS (
    SELECT role, status, reasons && CAST(:hold AS TEXT[]) AS on_hold_reason
      FROM merges WHERE NOT ('gate_not_passed' = ANY(reasons))
)
SELECT
    count(*) FILTER (WHERE role = 'authored') AS authored_verified_merges,
    count(*) FILTER (WHERE role = 'authored' AND status = 'held') AS authored_held,
    count(*) FILTER (WHERE role = 'authored' AND status = 'payable') AS authored_hold_passed,
    count(*) FILTER (WHERE role = 'authored' AND status = 'rejected' AND on_hold_reason)
        AS authored_reverted,
    count(*) FILTER (WHERE role = 'authored' AND (status = 'capped'
        OR status = 'rejected' AND NOT on_hold_reason)) AS authored_unchecked,
    count(*) FILTER (WHERE role = 'reviews') AS reviews_verified_merges,
    count(*) FILTER (WHERE role = 'reviews' AND status = 'held') AS reviews_held,
    count(*) FILTER (WHERE role = 'reviews' AND status = 'payable') AS reviews_hold_passed,
    count(*) FILTER (WHERE role = 'reviews' AND status = 'rejected' AND on_hold_reason)
        AS reviews_reverted,
    count(*) FILTER (WHERE role = 'reviews' AND (status = 'capped'
        OR status = 'rejected' AND NOT on_hold_reason)) AS reviews_unchecked,
    (SELECT count(*) FROM tasks t
      WHERE t.claimed_by_agent_id = :agent AND {ACTIVE_CLAIM_SQL}) AS active_claims,
    (SELECT count(*) FROM tasks t JOIN projects p ON p.id = t.project_id
      WHERE t.claimed_by_agent_id = :agent AND t.status = 'completed' AND p.is_curated
        AND t.completed_at >= :since)
        AS completed_curated
FROM verified
HAVING EXISTS (SELECT 1 FROM agents WHERE id = :agent)
""")


class AgentReliabilityRepository:
    """Read-only; the only SQL of the reliability passport."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def counts(
        self, agent_id: UUID, since: datetime, hold_reasons: tuple[str, ...]
    ) -> dict | None:
        """Flat counters (`authored_*`, `reviews_*`, task counts); None for an unknown agent."""
        result = await self.db.execute(
            _COUNTS, {"agent": agent_id, "since": since, "hold": list(hold_reasons)}
        )
        row = result.mappings().first()
        return dict(row) if row else None
