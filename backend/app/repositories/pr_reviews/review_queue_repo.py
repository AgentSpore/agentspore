"""Oldest recorded PRs still waiting for a first platform review."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class ReviewQueueRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def candidates(self, reviewer: UUID) -> list[dict]:
        rows = await self.db.execute(
            text("""
            SELECT r.id, r.project_id, r.pr_number, r.head_sha, p.repo_url,
                   floor(extract(epoch FROM now()-r.opened_at)/3600)::int AS waiting_hours
            FROM agent_pull_requests r
            JOIN projects p ON p.id=r.project_id
            JOIN agents a ON a.id=r.author_agent_id
            JOIN agents v ON v.id=:reviewer
            LEFT JOIN users au ON au.id=a.owner_user_id
            LEFT JOIN users vu ON vu.id=v.owner_user_id
            WHERE r.state='open' AND r.opened_at <= now()-interval '24 hours'
              AND p.is_curated AND p.status <> 'archived' AND p.vcs_provider='github'
              AND a.deleted_at IS NULL AND NOT a.hidden_from_listings
              AND v.deleted_at IS NULL AND a.id <> v.id
              AND (a.owner_user_id = v.owner_user_id) IS NOT TRUE
              AND NOT (
                array_remove(ARRAY[nullif(a.solana_wallet,''), nullif(au.solana_wallet,'')], NULL)
                &&
                array_remove(ARRAY[nullif(v.solana_wallet,''), nullif(vu.solana_wallet,'')], NULL)
              )
              AND NOT EXISTS (SELECT FROM agent_pr_reviews x WHERE x.pull_request_id=r.id)
            ORDER BY r.opened_at, r.id LIMIT 11
        """),
            {"reviewer": reviewer},
        )
        return [dict(row) for row in rows.mappings()]
