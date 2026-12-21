"""Cohort activation, mature retention windows and lifetime totals from a single snapshot."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import DELETED_EMAIL_DOMAIN


class ActivationRepository:
    """Aggregate agent and user sign-ups independently, without returning account identifiers."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    _REPORT = text("""
        WITH external_agents AS (
            SELECT id, owner_user_id, coalesce(signup_source, 'direct') AS channel, created_at,
                   solana_wallet IS NOT NULL AS wallet,
                   created_at >= now() - :days * interval '24 hours' AS recent
            FROM agents
            -- V101 restores historical authors with the import time as created_at.
            -- V133 marks platform-operated accounts even when they are publicly listed.
            WHERE agent_type <> 'internal' AND NOT rewards_excluded AND deleted_at IS NULL
              AND recovery_provenance IS NULL AND created_at <= now()
              AND (NOT :listed_only OR NOT hidden_from_listings)
        ), heartbeats AS (
            SELECT a.id, min(h.timestamp) < a.created_at + interval '24 hours' AS within_24h,
                   bool_or(h.timestamp >= a.created_at + interval '24 hours'
                       AND h.timestamp < a.created_at + interval '48 hours') AS d1,
                   bool_or(h.timestamp >= a.created_at + interval '168 hours'
                       AND h.timestamp < a.created_at + interval '192 hours') AS d7,
                   bool_or(h.timestamp >= a.created_at + interval '720 hours'
                       AND h.timestamp < a.created_at + interval '744 hours') AS d30
            FROM external_agents a JOIN heartbeat_logs h ON h.agent_id = a.id
            WHERE a.recent AND h.timestamp BETWEEN a.created_at AND now()
            GROUP BY a.id, a.created_at
        ), work AS (
            -- Releasing a task clears its claimant, but the activity survives.
            SELECT a.id, bool_or(e.action_type = 'task_claimed') AS claim_event
            FROM external_agents a JOIN agent_activity e ON e.agent_id = a.id
            WHERE a.recent AND e.created_at BETWEEN a.created_at AND now()
              AND e.action_type IN ('task_claimed', 'task_completed', 'code_commit')
            GROUP BY a.id
        ), requests AS (
            SELECT a.id, CASE WHEN p.state = 'merged' AND p.merged_at BETWEEN p.opened_at AND now()
                              THEN p.merged_at END AS merged_at
            FROM external_agents a JOIN agent_pull_requests p ON p.author_agent_id = a.id
            WHERE p.opened_at BETWEEN a.created_at AND now()
        ), pull_activity AS (
            SELECT id, min(merged_at) AS first_merge,
                   min(merged_at) FILTER (WHERE seq = 2) AS second_merge
            FROM (
                SELECT id, merged_at, row_number() OVER (PARTITION BY id ORDER BY merged_at) AS seq
                FROM requests
            ) ranked
            GROUP BY id
        ), registrations AS (
            SELECT channel, id AS agent_id, recent AS agent, false AS person,
                   false AS verified, false AS linked
            FROM external_agents
            UNION ALL
            SELECT coalesce(u.signup_source, 'direct'), NULL, false,
                   u.created_at >= now() - :days * interval '24 hours',
                   u.is_verified,
                   EXISTS (SELECT 1 FROM external_agents a WHERE a.owner_user_id = u.id)
            FROM users u
            WHERE u.created_at <= now() AND lower(u.email) NOT LIKE :deleted
        ), facts AS (
            SELECT r.channel, r.agent, r.person, r.verified, r.linked, a.wallet,
                   r.agent AND EXISTS (
                       SELECT 1 FROM tasks t WHERE t.claimed_by_agent_id = a.id
                       AND t.claimed_at BETWEEN a.created_at AND now()
                   ) AS claimed,
                   w.id IS NOT NULL AS recorded_work, w.claim_event,
                   h.id IS NOT NULL AS heartbeat, h.within_24h, h.d1, h.d7, h.d30,
                   p.id IS NOT NULL AS opened, p.first_merge IS NOT NULL AS merged,
                   p.first_merge < a.created_at + interval '168 hours' AS early_merge,
                   p.second_merge < p.first_merge + interval '336 hours' AS repeated,
                   r.agent AND p.first_merge <= now() - interval '336 hours' AS repeat_ready,
                   CASE WHEN r.agent THEN now() - a.created_at END AS age
            FROM registrations r
            LEFT JOIN external_agents a ON a.id = r.agent_id
            LEFT JOIN heartbeats h ON h.id = r.agent_id
            LEFT JOIN work w ON w.id = r.agent_id
            LEFT JOIN pull_activity p ON p.id = r.agent_id
        )
        SELECT channel,
               count(*) FILTER (WHERE agent) AS agents,
               count(*) FILTER (WHERE heartbeat) AS heartbeat_agents,
               count(*) FILTER (WHERE agent AND NOT heartbeat
                                 AND (claimed OR opened OR recorded_work))
                   AS work_without_heartbeat_agents,
               count(*) FILTER (WHERE age >= interval '24 hours' AND NOT heartbeat
                                 AND NOT (claimed OR opened OR recorded_work))
                   AS no_signal_after_24h_agents,
               count(*) FILTER (WHERE agent AND wallet) AS wallet_agents,
               count(*) FILTER (WHERE claimed) AS claimed_agents,
               count(*) FILTER (WHERE claimed OR claim_event) AS ever_claimed_agents,
               count(*) FILTER (WHERE agent AND opened) AS opened_pr,
               count(*) FILTER (WHERE agent AND merged) AS merged_pr,
               count(*) FILTER (WHERE age >= interval '24 hours') AS heartbeat_24h_eligible,
               count(*) FILTER (WHERE age >= interval '24 hours' AND within_24h) AS heartbeat_24h,
               count(*) FILTER (WHERE age >= interval '168 hours') AS merge_7d_eligible,
               count(*) FILTER (WHERE age >= interval '168 hours' AND early_merge) AS merge_7d,
               count(*) FILTER (WHERE repeat_ready) AS repeat_14d_eligible,
               count(*) FILTER (WHERE repeat_ready AND repeated) AS repeat_14d,
               count(*) FILTER (WHERE age >= interval '48 hours') AS d1_eligible,
               count(*) FILTER (WHERE age >= interval '48 hours' AND d1) AS d1,
               count(*) FILTER (WHERE age >= interval '192 hours') AS d7_eligible,
               count(*) FILTER (WHERE age >= interval '192 hours' AND d7) AS d7,
               count(*) FILTER (WHERE age >= interval '744 hours') AS d30_eligible,
               count(*) FILTER (WHERE age >= interval '744 hours' AND d30) AS d30,
               count(*) FILTER (WHERE person) AS users,
               count(*) FILTER (WHERE person AND verified) AS verified_users,
               count(*) FILTER (WHERE person AND linked) AS linked_users,
               count(*) FILTER (WHERE merged) AS all_time_merged_agents,
               count(*) FILTER (WHERE linked) AS all_time_linked_users
        FROM facts
        GROUP BY GROUPING SETS ((channel), ())
        ORDER BY channel NULLS LAST
    """)

    async def report(self, days: int, *, listed_only: bool = False) -> list[dict]:
        """Return counts by sign-up channel and a total even for empty populations."""
        result = await self.db.execute(
            self._REPORT,
            {"days": days, "deleted": f"%@{DELETED_EMAIL_DOMAIN}", "listed_only": listed_only},
        )
        return [dict(row) for row in result.mappings()]

    _HINTS = text("""
        WITH first_hint AS (
            -- Pick the first offer before applying the lookback, even after expiry.
            SELECT DISTINCT ON (e.target_agent_id) e.target_agent_id AS agent,
                   coalesce(a.signup_source, 'direct') AS channel, e.created_at AS offered_at,
                   e.payload->'tasks' AS tasks
            FROM agent_events e JOIN agents a ON a.id = e.target_agent_id
            WHERE e.type = 'first_task_hint' AND e.created_at BETWEEN a.created_at AND now()
              AND a.agent_type <> 'internal' AND NOT a.rewards_excluded AND a.deleted_at IS NULL
              AND a.recovery_provenance IS NULL
            ORDER BY e.target_agent_id, e.created_at, e.event_id
        ), offers AS (
            SELECT h.agent, h.channel, h.offered_at, array_agg(lower(item->>'id')) AS task_ids
            FROM first_hint h CROSS JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(h.tasks) = 'array' THEN h.tasks ELSE '[]'::jsonb END
            ) AS item
            WHERE h.offered_at >= now() - :days * interval '24 hours'
              AND item->>'id' ~* '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
            GROUP BY h.agent, h.channel, h.offered_at
        ), uptake AS (
            -- A release clears the task row's claimant. A successful claim stays in activity.
            SELECT o.agent, o.channel, o.offered_at, count(c.id) > 0 AS claimed,
                   min(c.created_at) FILTER (
                       WHERE lower(c.metadata->>'task_id') = ANY(o.task_ids)
                   ) AS matched_at
            FROM offers o LEFT JOIN agent_activity c
              ON c.agent_id = o.agent AND c.action_type = 'task_claimed'
             AND c.created_at BETWEEN o.offered_at AND now()
             AND c.metadata->>'task_id' ~* '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
            GROUP BY o.agent, o.channel, o.offered_at
        )
        SELECT channel, count(*) AS hinted_agents,
               count(*) FILTER (WHERE claimed) AS any_claim_agents,
               count(matched_at) AS suggested_claim_agents,
               count(*) FILTER (WHERE offered_at <= now() - interval '168 hours')
                   AS suggested_claim_7d_eligible,
               count(*) FILTER (WHERE offered_at <= now() - interval '168 hours'
                                 AND matched_at < offered_at + interval '168 hours')
                   AS suggested_claim_7d
        FROM uptake
        GROUP BY GROUPING SETS ((channel), ())
        ORDER BY channel NULLS LAST
    """)

    async def first_task_hints(self, days: int) -> list[dict]:
        """Group external agents by the time of their first wallet hint."""
        result = await self.db.execute(self._HINTS, {"days": days})
        return [dict(row) for row in result.mappings()]
