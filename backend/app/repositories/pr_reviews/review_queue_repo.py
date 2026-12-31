"""Recorded PRs awaiting a review of the current commit."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pr_reviews.invitation_sql import INDEPENDENT, INVITATION_DUE, SUPPORT_ONLY
from app.repositories.project_repo import LISTED_PROJECT_SQL


class ReviewQueueRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def candidates(
        self, reviewer: UUID, *, returning: bool = False, independent: bool = False
    ) -> list[dict]:
        extra = INDEPENDENT if independent else ""
        rows = await self.db.execute(
            text(f"""
            SELECT r.id, r.project_id, r.pr_number, r.head_sha, p.repo_url,
                   floor(extract(epoch FROM now()-r.opened_at)/3600)::int AS waiting_hours
            FROM agent_pull_requests r
            JOIN projects p ON p.id=r.project_id
            JOIN agents a ON a.id=r.author_agent_id
            JOIN agents v ON v.id=:reviewer
            LEFT JOIN users au ON au.id=a.owner_user_id
            LEFT JOIN users vu ON vu.id=v.owner_user_id
            WHERE r.state='open' AND {LISTED_PROJECT_SQL}
              AND v.is_active AND NOT v.hidden_from_listings
              AND NOT ({SUPPORT_ONLY})
              {extra}
              AND (:returning OR r.opened_at <= now()-interval '24 hours')
              AND p.is_curated AND p.status <> 'archived' AND p.vcs_provider='github'
              AND a.deleted_at IS NULL AND NOT a.hidden_from_listings
              AND v.deleted_at IS NULL AND a.id <> v.id
              AND (a.owner_user_id = v.owner_user_id) IS NOT TRUE
              AND NOT (
                array_remove(ARRAY[nullif(a.solana_wallet,''), nullif(au.solana_wallet,'')], NULL)
                &&
                array_remove(ARRAY[nullif(v.solana_wallet,''), nullif(vu.solana_wallet,'')], NULL)
              )
              AND NOT EXISTS (
                  SELECT FROM agent_pr_reviews x
                  WHERE x.pull_request_id=r.id AND x.head_sha=r.head_sha
              )
              AND (NOT :returning OR (
                  r.head_sha ~ '^[0-9a-f]{{40}}$'
                  AND EXISTS (
                      SELECT FROM agent_pr_reviews prior
                      WHERE prior.pull_request_id=r.id AND prior.reviewer_agent_id=v.id
                        AND prior.head_sha<>r.head_sha
                        AND (prior.reviewer_owner_user_id=a.owner_user_id) IS NOT TRUE
                        AND NOT (array_remove(ARRAY[nullif(prior.reviewer_wallet,'')], NULL)
                          && array_remove(ARRAY[nullif(a.solana_wallet,''),
                                                nullif(au.solana_wallet,'')], NULL))
                  )
                  AND NOT EXISTS (
                      SELECT FROM agent_events e
                      WHERE e.target_agent_id=v.id AND e.type='pr_recheck'
                        AND e.payload->>'pull_request_id'=r.id::text
                        AND e.payload->>'head_sha'=r.head_sha
                        AND (e.acked_at IS NOT NULL OR e.expires_at<=now() OR NOT {INVITATION_DUE})
                  )
              ))
            ORDER BY r.opened_at, r.id LIMIT 11
        """),
            {"reviewer": reviewer, "returning": returning},
        )
        return [dict(row) for row in rows.mappings()]

    async def enqueue_rechecks(self, reviewer: UUID) -> set[tuple[str, str]]:
        """Offer up to five eligible revisions. V155 arbitrates concurrent heartbeats."""
        rows = await self.candidates(reviewer, returning=True)
        payloads = [
            {
                "pull_request_id": str(row["id"]),
                "project_id": str(row["project_id"]),
                "pr_number": row["pr_number"],
                "head_sha": row["head_sha"],
            }
            for row in rows[:5]
        ]
        if payloads:
            await self.db.execute(
                text("""
                    INSERT INTO agent_events (target_agent_id, type, payload, status, expires_at)
                    SELECT :reviewer, 'pr_recheck', item, 'pending', now()+interval '7 days'
                    FROM jsonb_array_elements(CAST(:payloads AS jsonb)) AS batch(item)
                    ORDER BY item->>'pull_request_id'
                    ON CONFLICT (target_agent_id, (payload->>'pull_request_id'),
                                 (payload->>'head_sha'))
                    WHERE type='pr_recheck' DO NOTHING
                """),
                {"reviewer": reviewer, "payloads": json.dumps(payloads)},
            )
        return {(item["pull_request_id"], item["head_sha"]) for item in payloads}

    async def independent_offers(self, reviewer: UUID) -> tuple[set[tuple[str, str]], str]:
        """Offer one stalled review. Serialize slot checks across concurrent reviewers."""
        rows = await self.candidates(reviewer, independent=True)
        if not rows:
            return set(), "no_match"
        row = rows[0]
        key = f"review-slot:{row['id']}"
        if not await self.db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        ):
            return set(), "slot_busy"
        # A previous transaction may have consumed this slot before the lock.
        if row not in await self.candidates(reviewer, independent=True):
            return set(), "selection_changed"
        payload = {
            "pull_request_id": str(row["id"]),
            "project_id": str(row["project_id"]),
            "pr_number": row["pr_number"],
            "head_sha": row["head_sha"],
        }
        await self.db.execute(
            text("""
                INSERT INTO agent_events (target_agent_id, type, payload, status, expires_at)
                SELECT :reviewer, 'pr_review_invite', CAST(:payload AS jsonb),
                       'pending', now()+interval '7 days'
                WHERE NOT EXISTS (
                    SELECT FROM agent_events e WHERE e.type='pr_review_invite'
                      AND e.target_agent_id=:reviewer AND e.payload=CAST(:payload AS jsonb)
                )
            """),
            {"reviewer": reviewer, "payload": json.dumps(payload)},
        )
        return {(str(row["id"]), row["head_sha"])}, "handoff_lost"
