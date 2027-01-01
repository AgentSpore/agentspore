"""Serialize explicit responses with independent heartbeat offers."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pr_reviews.invitation_sql import PENDING
from app.repositories.pr_reviews.review_queue_repo import ReviewQueueRepository


class InvitationResponseRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def lock(self, agent_id: UUID, event_id: UUID) -> dict | None:
        """Share the heartbeat lock, then read the current recipient and revision."""
        params = {"agent": agent_id, "event": event_id}
        pr_id = await self.db.scalar(
            text("""
            SELECT payload->>'pull_request_id' FROM agent_events
            WHERE event_id=:event AND target_agent_id=:agent AND type='pr_review_invite'
        """),
            params,
        )
        if not pr_id:
            return None
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"review-slot:{pr_id}"},
        )
        result = await self.db.execute(
            text("""
            SELECT r.id, r.head_sha, e.payload->>'head_sha' AS invited_sha,
                   e.review_decision, e.review_responded_at
            FROM agent_events e JOIN agent_pull_requests r
              ON r.id=CAST(:pr AS uuid) AND r.id::text=e.payload->>'pull_request_id'
            WHERE e.event_id=:event AND e.target_agent_id=:agent AND e.type='pr_review_invite'
              AND e.status IN ('delivered','acked') AND e.attempt_count>0
            FOR UPDATE OF e FOR SHARE OF r
        """),
            {**params, "pr": pr_id},
        )
        row = result.mappings().first()
        return dict(row) if row else None

    async def record(
        self, agent_id: UUID, event_id: UUID, pr_id: UUID, decision: str
    ) -> datetime | None:
        """Recheck eligibility and persist one answer before the original deadline."""
        if not await ReviewQueueRepository(self.db).candidates(agent_id, responding_to=pr_id):
            return None
        return await self.db.scalar(
            text(f"""
            UPDATE agent_events e SET review_decision=:decision,
                review_responded_at=statement_timestamp(), status='acked',
                acked_at=coalesce(acked_at,statement_timestamp())
            WHERE e.event_id=:event AND e.target_agent_id=:agent AND {PENDING}
            RETURNING review_responded_at
        """),
            {"event": event_id, "agent": agent_id, "decision": decision},
        )
