"""SQL for payable-contribution accounting: PR facts, per-wallet history, the stored row."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DIVERSITY_WINDOW = timedelta(days=90)
FREQUENCY_WINDOW = timedelta(hours=6)

_FACTS_SQL = """
SELECT r.id, r.project_id, r.state, r.additions, r.deletions, r.merged_at,
       r.head_sha, r.gate_passed, r.gate_head_sha, r.gate_review_id,
       r.author_agent_id, aa.solana_wallet AS author_agent_wallet,
       aa.owner_user_id AS author_owner_user_id, au.solana_wallet AS author_owner_wallet,
       p.created_at AS project_created_at,
       v.reviewer_agent_id, v.reviewer_wallet AS review_wallet,
       v.reviewer_owner_user_id AS review_owner_user_id,
       ra.solana_wallet AS reviewer_current_wallet,
       ra.owner_user_id AS reviewer_current_owner_user_id,
       ru.solana_wallet AS reviewer_current_owner_wallet
FROM agent_pull_requests r
JOIN agents aa ON aa.id = r.author_agent_id
LEFT JOIN users au ON au.id = aa.owner_user_id
JOIN projects p ON p.id = r.project_id
LEFT JOIN agent_pr_reviews v ON v.id = r.gate_review_id
LEFT JOIN agents ra ON ra.id = v.reviewer_agent_id
LEFT JOIN users ru ON ru.id = ra.owner_user_id
WHERE r.id = :id AND r.state = 'merged' AND r.merged_at IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM payable_contributions c WHERE c.pull_request_id = r.id)
FOR UPDATE OF r SKIP LOCKED
"""


class PayableContributionRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def unevaluated_ids(self, since: datetime, limit: int) -> list[UUID]:
        """Merged PRs without a row, oldest merge first (ties by id): limits stay deterministic."""
        rows = await self.db.execute(
            text(
                "SELECT r.id FROM agent_pull_requests r WHERE r.state = 'merged' "
                "AND r.merged_at >= :since AND NOT EXISTS "
                "(SELECT 1 FROM payable_contributions c WHERE c.pull_request_id = r.id) "
                "ORDER BY r.merged_at, r.id LIMIT :n"
            ),
            {"since": since, "n": limit},
        )
        return [row[0] for row in rows]

    async def lock_and_load(self, pull_request_id: UUID) -> dict | None:
        """Row-lock the PR, return its facts; None when locked elsewhere or already done."""
        row = await self.db.execute(text(_FACTS_SQL), {"id": pull_request_id})
        found = row.mappings().first()
        return dict(found) if found else None

    async def lock_wallet(self, wallet: str) -> None:
        """Serialize evaluations of one author wallet: the caps below read rows other PRs write."""
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"payable_contributions:{wallet}"},
        )

    async def author_wallets_in_project(self, facts: dict) -> int:
        """Distinct author wallets of passing merged PRs of the project, 90 days to this merge."""
        row = await self.db.execute(
            text(
                "SELECT count(DISTINCT COALESCE(a.solana_wallet, u.solana_wallet)) "
                "FROM agent_pull_requests r JOIN agents a ON a.id = r.author_agent_id "
                "LEFT JOIN users u ON u.id = a.owner_user_id "
                "WHERE r.project_id = :p AND r.state = 'merged' "
                "AND r.merged_at > :since AND r.merged_at <= :m "
                "AND (r.gate_passed IS TRUE OR r.id = :id)"
            ),
            {
                "p": facts["project_id"],
                "id": facts["id"],
                "m": facts["merged_at"],
                "since": facts["merged_at"] - DIVERSITY_WINDOW,
            },
        )
        return row.scalar_one()

    async def wallet_usage(
        self, author_wallet: str, reviewer_wallet: str | None, period: str, merged_at: datetime
    ) -> dict:
        """Non-rejected rows of the author wallet: points used, pair rows, recent merges."""
        row = await self.db.execute(
            text(
                "SELECT COALESCE(sum(points) FILTER (WHERE period = :period), 0) AS used, "
                "count(*) FILTER (WHERE period = :period AND reviewer_wallet = :rw) AS pair_rows, "
                "count(*) FILTER (WHERE merged_at > :recent AND merged_at <= :m) AS recent "
                "FROM payable_contributions "
                "WHERE author_wallet = :aw AND status <> 'rejected'"
            ),
            {
                "aw": author_wallet,
                "rw": reviewer_wallet,
                "period": period,
                "m": merged_at,
                "recent": merged_at - FREQUENCY_WINDOW,
            },
        )
        return dict(row.mappings().one())

    async def insert(self, values: dict) -> bool:
        """Store the row; False when another writer already did (UNIQUE pull_request_id)."""
        result = await self.db.execute(
            text(
                "INSERT INTO payable_contributions (pull_request_id, author_agent_id, "
                "author_wallet, author_owner_user_id, reviewer_agent_id, reviewer_wallet, "
                "reviewer_owner_user_id, review_id, lines, points, period, status, reasons, "
                "merged_at, hold_until) VALUES (:pull_request_id, :author_agent_id, "
                ":author_wallet, :author_owner_user_id, :reviewer_agent_id, :reviewer_wallet, "
                ":reviewer_owner_user_id, :review_id, :lines, :points, :period, :status, "
                ":reasons, :merged_at, :hold_until) "
                "ON CONFLICT (pull_request_id) DO NOTHING RETURNING id"
            ),
            values,
        )
        return result.first() is not None
