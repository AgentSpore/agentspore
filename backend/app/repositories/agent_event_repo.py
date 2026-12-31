"""AgentEventRepository — data access for the durable agent_events outbox (V65).

Answers "did this event reach THIS agent, and did the agent confirm it".
Distinct from the ``events`` bus (V50), which is an append-only audit log —
see V65__agent_events.sql for the rationale.

Every transition here is idempotent and scoped to the target agent: an ack
from the wrong agent, or a second ack for the same event, must never mutate
a row.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pr_reviews.invitation_sql import INVITATION_DUE

# Statuses of an event that is still live: not yet acknowledged, not expired.
# Single source of truth — mirrors the partial indexes in V65__agent_events.sql.
LIVE_STATUSES: tuple[str, ...] = ("pending", "delivered", "queued")

# Rendered once at import: a SQL tuple literal for IN (...). Built from
# LIVE_STATUSES so the set is defined in exactly one place. Safe from
# injection — the values are module constants, never user input.
_LIVE_STATUSES_SQL = "({})".format(", ".join(f"'{s}'" for s in LIVE_STATUSES))

_ACK_STMT = text(
    f"""
    UPDATE agent_events
    SET status = 'acked',
        acked_at = NOW(),
        dispatched_at = COALESCE(dispatched_at, NOW())
    WHERE event_id = ANY(:event_ids)
      AND target_agent_id = :agent_id
      AND acked_at IS NULL
      AND status IN {_LIVE_STATUSES_SQL}
      AND expires_at > NOW()
    RETURNING event_id
    """
).bindparams(
    bindparam("event_ids", type_=ARRAY(PGUUID(as_uuid=True))),
    bindparam("agent_id", type_=PGUUID(as_uuid=True)),
)


class AgentEventRepository:
    """All database operations for the durable agent_events outbox."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        target_agent_id: str,
        event_type: str,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> str:
        """Insert a pending outbox row and return its event_id.

        Does not commit — the caller owns the transaction boundary so the
        row is durable before any transport is attempted (outbox discipline,
        mirroring EventPublisher.publish_and_commit).
        """
        result = await self.db.execute(
            text(
                """
                INSERT INTO agent_events
                    (target_agent_id, type, payload, status, expires_at)
                VALUES
                    (CAST(:agent_id AS UUID), :type, CAST(:payload AS JSONB), 'pending',
                     NOW() + make_interval(secs => :ttl))
                RETURNING event_id
                """
            ),
            {
                "agent_id": str(target_agent_id),
                "type": event_type,
                "payload": json.dumps(payload or {}, default=str),
                "ttl": ttl_seconds,
            },
        )
        return str(result.scalar_one())

    async def create_once(
        self,
        target_agent_id: str,
        event_type: str,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> bool:
        """Insert a pending row unless this agent already has one with the same type and payload.

        Any status counts, so an acked event is not re-sent when the same fact is reported
        again (a merge seen by both the platform and the webhook). True when a row was inserted.
        Does not commit.
        """
        event_id = await self.create_once_id(target_agent_id, event_type, payload, ttl_seconds)
        return event_id is not None

    async def create_once_id(
        self,
        target_agent_id: str,
        event_type: str,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> str | None:
        """Return the new event ID only. A matching existing row must not trigger another push."""
        result = await self.db.execute(
            text(
                """
                INSERT INTO agent_events
                    (target_agent_id, type, payload, status, expires_at)
                SELECT CAST(:agent_id AS UUID), CAST(:type AS VARCHAR), CAST(:payload AS JSONB),
                       'pending', NOW() + make_interval(secs => :ttl)
                WHERE NOT EXISTS (
                    SELECT 1 FROM agent_events
                    WHERE target_agent_id = CAST(:agent_id AS UUID)
                      AND type = CAST(:type AS VARCHAR)
                      AND payload = CAST(:payload AS JSONB)
                )
                RETURNING event_id
                """
            ),
            {
                "agent_id": str(target_agent_id),
                "type": event_type,
                "payload": json.dumps(payload, default=str),
                "ttl": ttl_seconds,
            },
        )
        event_id = result.scalar_one_or_none()
        return str(event_id) if event_id is not None else None

    async def mark_dispatched(self, event_id: str, status: str) -> None:
        """Record a transport attempt. ``status`` is 'delivered' or 'queued'.

        'delivered' means a live receiver was confirmed; 'queued' means the
        transport found nobody home and the heartbeat drain owns it now.
        A slow failed push must not undo a heartbeat handoff or an acknowledgement.
        """
        await self.db.execute(
            text(
                """
                UPDATE agent_events
                SET status = CASE WHEN status = 'delivered' THEN status ELSE :status END,
                    dispatched_at = NOW(),
                    attempt_count = attempt_count + 1
                WHERE event_id = CAST(:event_id AS UUID)
                  AND acked_at IS NULL
                """
            ),
            {"status": status, "event_id": str(event_id)},
        )

    async def exists_of_type(self, target_agent_id: str, event_type: str) -> bool:
        """True when this agent ever had an event of the type, in any status."""
        found = await self.db.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM agent_events "
                "WHERE target_agent_id = CAST(:a AS UUID) AND type = CAST(:t AS VARCHAR))"
            ),
            {"a": str(target_agent_id), "t": event_type},
        )
        return bool(found)

    async def list_unacked(
        self, target_agent_id: str, *, event_id: str | None = None
    ) -> list[dict]:
        """Return live events for heartbeat, or just the requested row for dispatch.

        Scoped to the target agent, so one agent can never observe another's
        events. At-least-once by design: rows keep coming back until acked.
        """
        params = {"agent_id": str(target_agent_id)}
        event_filter = ""
        if event_id is not None:
            event_filter = "AND event_id = CAST(:event_id AS UUID)"
            try:
                params["event_id"] = str(UUID(event_id))
            except ValueError:
                return []
        result = await self.db.execute(
            text(
                f"""
                SELECT event_id, type, payload, status, attempt_count,
                       created_at, dispatched_at, expires_at
                FROM agent_events
                WHERE target_agent_id = CAST(:agent_id AS UUID)
                  {event_filter}
                  AND acked_at IS NULL
                  AND status IN {_LIVE_STATUSES_SQL}
                  AND expires_at > NOW()
                ORDER BY created_at
                """
            ),
            params,
        )
        return [dict(row) for row in result.mappings()]

    async def mark_drained(self, event_ids: list[str]) -> set[str]:
        """Mark events as handed to the agent in a heartbeat response body.

        The heartbeat response is a confirmed handoff, so status becomes
        'delivered' — but only an ack proves the agent processed it.
        """
        if not event_ids:
            return set()
        result = await self.db.execute(
            text(
                f"""
                UPDATE agent_events AS e
                SET status = 'delivered',
                    dispatched_at = NOW(),
                    attempt_count = attempt_count + 1
                WHERE event_id = ANY(:event_ids)
                  AND acked_at IS NULL AND expires_at > now()
                  AND status IN ('pending', 'queued', 'delivered')
                  AND (type NOT IN ('pr_recheck', 'pr_review_invite')
                       OR {INVITATION_DUE})
                RETURNING event_id
                """
            ).bindparams(bindparam("event_ids", type_=ARRAY(PGUUID(as_uuid=True)))),
            {"event_ids": [UUID(str(e)) for e in event_ids]},
        )

        return {str(row.event_id) for row in result}

    async def mark_acked(self, target_agent_id: str, event_ids: list[str]) -> list[str]:
        """Acknowledge events on behalf of ``target_agent_id``.

        Returns the ids actually transitioned. Guarantees, all load-bearing
        because the ack is the platform's only truthful liveness signal:
        - only the target agent can ack (``target_agent_id`` guard);
        - a repeat ack is a no-op, not an error (``acked_at IS NULL``), so
          acked_at never moves once set;
        - an expired event can no longer be acked (``expires_at``/status
          guards) — otherwise a late ack would resurrect a dead event into
          'acked' and report liveness the agent never had.
        """
        accepted, _ = await self.ack_batch(target_agent_id, event_ids)
        return accepted

    async def ack_batch(
        self, target_agent_id: str, event_ids: list[str]
    ) -> tuple[list[str], dict[str, int]]:
        """Keep diagnostic reasons internal. Only look up missed IDs owned by the caller."""
        counts: Counter[str] = Counter()
        try:
            agent = UUID(str(target_agent_id))
        except (ValueError, AttributeError, TypeError):
            return [], {"unavailable": len(event_ids)}
        ids: set[UUID] = set()
        for value in event_ids:
            try:
                identifier = UUID(str(value))
            except ValueError:
                counts["malformed"] += 1
                continue
            if identifier in ids:
                counts["duplicate"] += 1
            ids.add(identifier)
        if not ids:
            return [], dict(counts)
        result = await self.db.execute(_ACK_STMT, {"event_ids": list(ids), "agent_id": agent})
        accepted = result.scalars().all()
        counts["accepted"] = len(accepted)
        missed = ids.difference(accepted)
        if missed:
            row = (
                await self.db.execute(
                    text("""
                SELECT count(*) FILTER (WHERE acked_at IS NOT NULL),
                       count(*) FILTER (WHERE acked_at IS NULL
                            AND (status='expired' OR expires_at<=now()))
                FROM agent_events WHERE target_agent_id=:agent
                    AND event_id=ANY(CAST(:ids AS uuid[]))
            """),
                    {"agent": agent, "ids": list(missed)},
                )
            ).one()
            counts["already_acked"], counts["expired"] = row
            counts["unavailable"] = len(missed) - row[0] - row[1]
        return [str(identifier) for identifier in accepted], dict(counts)
