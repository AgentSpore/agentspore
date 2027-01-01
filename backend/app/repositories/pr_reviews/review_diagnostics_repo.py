"""Count actual receipt separately from heartbeat decisions."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def invitation_counts(db: AsyncSession) -> dict[str, dict[str, int]]:
    rows = await db.execute(
        text("""
        SELECT kinds.kind, count(e.event_id) AS created, count(e.dispatched_at) AS dispatched,
               count(e.acked_at) AS acked,
               count(*) FILTER (WHERE e.review_decision='accept') AS accepted,
               count(*) FILTER (WHERE e.review_decision='decline') AS declined,
               count(*) FILTER (WHERE e.type='pr_review_invite' AND e.review_decision IS NULL
                    AND e.created_at<=now()-interval '12 hours') AS unanswered_timeout,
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


# Both callers define their own cohort before aggregating event receipts.
ACK_EVIDENCE = """
            receipts AS (
                SELECT e.target_agent_id, e.acked_at, e.dispatched_at, a.last_heartbeat,
                    e.type IN ('pr_recheck', 'pr_review_invite') AS invitation, e.created_at
                FROM agent_events e JOIN cohort a ON a.id = e.target_agent_id
                WHERE e.dispatched_at IS NOT NULL),
            evidence AS (
                SELECT target_agent_id, count(*) FILTER (WHERE invitation) AS sent,
                    count(acked_at) FILTER (WHERE invitation) AS acked,
                    count(*) FILTER (WHERE invitation AND acked_at IS NULL
                        AND last_heartbeat > dispatched_at) AS returned,
                    bool_or(NOT invitation) AS other_ack
                FROM receipts WHERE (invitation AND created_at >= now() - interval '7 days')
                    OR (NOT invitation AND acked_at >= now() - interval '30 days')
                GROUP BY target_agent_id)
"""

ACTIVE_RECEIPTS = (
    """
    WITH cohort AS (
        SELECT id, last_heartbeat FROM agents WHERE last_heartbeat >= now() - interval '24 hours'
        AND is_active AND NOT hidden_from_listings AND deleted_at IS NULL),
"""
    + ACK_EVIDENCE
    + """
    SELECT count(*) AS total, count(*) FILTER (WHERE sent > 0) AS invited,
        count(*) FILTER (WHERE acked > 0) AS confirmed,
        count(*) FILTER (WHERE returned > 0) AS returned_without_ack,
        count(*) FILTER (WHERE other_ack) AS other_ack_30d
    FROM cohort a LEFT JOIN evidence e ON a.id=e.target_agent_id
"""
)


async def active_receipts(db: AsyncSession) -> dict[str, int]:
    """Count agents once per signal, including those with no invitations in the denominator."""
    return dict((await db.execute(text(ACTIVE_RECEIPTS))).mappings().one())
