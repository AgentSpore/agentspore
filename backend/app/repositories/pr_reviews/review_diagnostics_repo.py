"""Count actual receipt separately from heartbeat decisions."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def invitation_counts(db: AsyncSession) -> dict[str, dict[str, int]]:
    rows = await db.execute(
        text("""
        SELECT kinds.kind, count(e.event_id) AS created, count(e.dispatched_at) AS dispatched,
               count(e.acked_at) AS acked,
               count(*) FILTER (WHERE e.acked_at IS NULL AND e.expires_at>now()
                    AND a.last_heartbeat>e.dispatched_at) AS returned_without_ack,
               count(*) FILTER (WHERE e.acked_at IS NULL AND e.attempt_count>=3
                    AND e.expires_at>now()) AS exhausted
        FROM (VALUES ('pr_review_invite'), ('pr_recheck')) AS kinds(kind)
        LEFT JOIN agent_events e ON e.type=kinds.kind AND e.created_at>=now()-interval '7 days'
        LEFT JOIN agents a ON a.id=e.target_agent_id
        GROUP BY kinds.kind
    """)
    )
    return {row["kind"]: {k: v for k, v in row.items() if k != "kind"} for row in rows.mappings()}
