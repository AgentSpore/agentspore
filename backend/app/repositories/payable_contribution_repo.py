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
       aa.rewards_excluded AS author_excluded,
       p.created_at AS project_created_at, p.is_curated,
       v.reviewer_agent_id, v.reviewer_wallet AS review_wallet,
       v.reviewer_owner_user_id AS review_owner_user_id,
       ra.solana_wallet AS reviewer_current_wallet,
       ra.owner_user_id AS reviewer_current_owner_user_id,
       ra.rewards_excluded AS reviewer_excluded,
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


async def author_wallet_counts(
    db: AsyncSession,
    project_ids: list[UUID],
    *,
    since: datetime,
    until: datetime | None = None,
    including: UUID | None = None,
) -> dict[UUID, int]:
    """Distinct author wallets of passing merged PRs per project, merged after `since`.

    `until`, when given, also bounds the merge time from above.

    The one definition of project diversity: payable evaluation counts the PR being judged too
    (`including`, even before its gate verdict is stored); the task feed counts none.
    """
    rows = await db.execute(
        text(
            "SELECT r.project_id, count(DISTINCT COALESCE(a.solana_wallet, u.solana_wallet)) "
            "FROM agent_pull_requests r JOIN agents a ON a.id = r.author_agent_id "
            "LEFT JOIN users u ON u.id = a.owner_user_id "
            "WHERE r.project_id = ANY(:projects) AND r.state = 'merged' "
            "AND r.merged_at > :since "
            "AND (CAST(:until AS timestamptz) IS NULL OR r.merged_at <= :until) "
            "AND (r.gate_passed IS TRUE OR r.id = CAST(:including AS uuid)) "
            "GROUP BY r.project_id"
        ),
        {"projects": project_ids, "since": since, "until": until, "including": including},
    )
    return {row[0]: row[1] for row in rows}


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

    async def lock_parties(self, *parties: tuple[str | None, UUID]) -> None:
        """Serialize evaluations touching the same parties: the caps read rows other PRs write.

        Each party is (wallet, agent); both keys the caps count by are locked. All keys of the PR
        (author and reviewer) go into one sorted list, so crossed PRs A->B and B->A cannot deadlock.
        """
        keys = set()
        for wallet, agent_id in parties:
            keys.add(f"payable_contributions:agent:{agent_id}")
            if wallet:
                keys.add(f"payable_contributions:wallet:{wallet}")
        for key in sorted(keys):
            await self.db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key}
            )

    async def author_wallets_in_project(self, facts: dict) -> int:
        """Distinct author wallets of passing merged PRs of the project, 90 days to this merge."""
        counts = await author_wallet_counts(
            self.db,
            [facts["project_id"]],
            since=facts["merged_at"] - DIVERSITY_WINDOW,
            until=facts["merged_at"],
            including=facts["id"],
        )
        return counts.get(facts["project_id"], 0)

    async def author_usage(self, facts: dict, wallet: str | None, period: str) -> dict:
        """Non-rejected rows of the same author (wallet or agent): pair rows and neighbours.

        Counting by agent too means rebinding the wallet does not reset the caps. Rows reviewed by a
        platform agent (rewards_excluded) are not pair rows: it earns nothing, so no collusion.
        Neighbours are rows merged within the frequency window on either side, so evaluation
        order is irrelevant.
        """
        merged_at = facts["merged_at"]
        row = await self.db.execute(
            text(
                "SELECT count(*) FILTER (WHERE c.period = :period AND (c.reviewer_wallet = :rw "
                "OR c.reviewer_agent_id = :rid) AND NOT COALESCE(r.rewards_excluded, false)) "
                "AS pair_rows, "
                "count(*) FILTER (WHERE c.merged_at > :lo AND c.merged_at < :hi) AS recent "
                "FROM payable_contributions c LEFT JOIN agents r ON r.id = c.reviewer_agent_id "
                "WHERE c.status <> 'rejected' "
                "AND (c.author_wallet = :aw OR c.author_agent_id = :aid)"
            ),
            {
                "aw": wallet,
                "aid": facts["author_agent_id"],
                "rw": facts["review_wallet"],
                "rid": facts["reviewer_agent_id"],
                "period": period,
                "lo": merged_at - FREQUENCY_WINDOW,
                "hi": merged_at + FREQUENCY_WINDOW,
            },
        )
        return dict(row.mappings().one())

    async def insert(self, values: dict) -> UUID | None:
        """Store the row, return its id; None when another writer already did (UNIQUE PR)."""
        result = await self.db.execute(
            text(
                "INSERT INTO payable_contributions (pull_request_id, project_id, author_agent_id, "
                "author_wallet, author_owner_user_id, reviewer_agent_id, reviewer_wallet, "
                "reviewer_owner_user_id, review_id, lines, points, period, status, reasons, "
                "merged_at, hold_until) VALUES (:pull_request_id, :project_id, :author_agent_id, "
                ":author_wallet, :author_owner_user_id, :reviewer_agent_id, :reviewer_wallet, "
                ":reviewer_owner_user_id, :review_id, :lines, :points, :period, :status, "
                ":reasons, :merged_at, :hold_until) "
                "ON CONFLICT (pull_request_id) DO NOTHING RETURNING id"
            ),
            values,
        )
        found = result.first()
        return found[0] if found else None

    async def due_held_ids(self, limit: int) -> list[UUID]:
        """Held rows past hold_until not checked in the last hour, least recently checked first.

        evaluated_at doubles as "last checked": a row that stays held is touched, so rows GitHub
        cannot answer for do not crowd the batch.
        """
        rows = await self.db.execute(
            text(
                "SELECT id FROM payable_contributions WHERE status = 'held' "
                "AND hold_until <= now() AND evaluated_at <= now() - interval '1 hour' "
                "ORDER BY evaluated_at, id LIMIT :n"
            ),
            {"n": limit},
        )
        return [row[0] for row in rows]

    async def load_due_held(self, row_id: UUID) -> dict | None:
        """A still-held, still-due row with its PR facts; None when it changed."""
        row = await self.db.execute(
            text(
                "SELECT c.id, c.pull_request_id, c.merged_at, r.pr_number, r.merge_commit_sha, "
                "p.title FROM payable_contributions c "
                "LEFT JOIN agent_pull_requests r ON r.id = c.pull_request_id "
                "LEFT JOIN projects p ON p.id = c.project_id "
                "WHERE c.id = :id AND c.status = 'held' AND c.hold_until <= now()"
            ),
            {"id": row_id},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def settle(self, row_id: UUID, status: str, reasons: list[str]) -> bool:
        """Move a held row to payable or rejected; False when it is no longer held."""
        result = await self.db.execute(
            text(
                "UPDATE payable_contributions SET status = CAST(:s AS varchar), "
                "points = CASE WHEN CAST(:s AS varchar) = 'rejected' THEN 0 ELSE points END, "
                "reasons = reasons || CAST(:added AS text[]), evaluated_at = now() "
                "WHERE id = :id AND status = 'held' RETURNING id"
            ),
            {"id": row_id, "s": status, "added": reasons},
        )
        return result.first() is not None

    async def touch(self, row_id: UUID) -> None:
        """Mark a row that stays held as just checked."""
        await self.db.execute(
            text(
                "UPDATE payable_contributions SET evaluated_at = now() "
                "WHERE id = :id AND status = 'held'"
            ),
            {"id": row_id},
        )

    async def list_period(self, period: str, status: str | None) -> list[dict]:
        """Rows of a period with PR number, oldest merge first; read-only."""
        rows = await self.db.execute(
            text(
                "SELECT c.id, r.pr_number, c.project_id, c.author_agent_id, c.author_wallet, "
                "c.status, c.points, c.reasons, c.merged_at, c.hold_until "
                "FROM payable_contributions c "
                "LEFT JOIN agent_pull_requests r ON r.id = c.pull_request_id "
                "WHERE c.period = :period "
                "AND (CAST(:status AS text) IS NULL OR c.status = :status) "
                "ORDER BY c.merged_at, c.id"
            ),
            {"period": period, "status": status},
        )
        return [dict(row) for row in rows.mappings()]

    async def lock_for_readmission(self, row_id: UUID) -> dict | None:
        """Row-lock a row with what readmission needs: author flag and whether it was readmitted."""
        found = await self.db.execute(
            text(
                "SELECT c.id, c.status, c.reasons, c.points, c.lines, c.period, c.merged_at, "
                "c.author_wallet, "
                "c.author_agent_id, COALESCE(a.rewards_excluded, false) AS author_excluded, "
                "COALESCE(r.rewards_excluded, false) AS reviewer_excluded, "
                "EXISTS (SELECT 1 FROM contribution_readmissions x WHERE x.contribution_id = c.id) "
                "AS readmitted FROM payable_contributions c "
                "LEFT JOIN agents a ON a.id = c.author_agent_id "
                "LEFT JOIN agents r ON r.id = c.reviewer_agent_id WHERE c.id = :id FOR UPDATE OF c"
            ),
            {"id": row_id},
        )
        row = found.mappings().first()
        return dict(row) if row else None

    async def readmit(self, row_id: UUID, status: str, points: int, reasons: list[str]) -> bool:
        """Move a rejected row back to the payout path; False when it is no longer rejected."""
        result = await self.db.execute(
            text(
                "UPDATE payable_contributions SET status = :s, points = :p, reasons = :r, "
                "evaluated_at = now() WHERE id = :id AND status = 'rejected' RETURNING id"
            ),
            {"id": row_id, "s": status, "p": points, "r": reasons},
        )
        return result.first() is not None

    async def record_readmission(self, values: dict) -> None:
        """Audit line of a readmission, written in the same transaction as the update."""
        await self.db.execute(
            text(
                "INSERT INTO contribution_readmissions (contribution_id, previous_status, "
                "previous_reasons, previous_points, new_status, new_points, reason) "
                "VALUES (:contribution_id, :previous_status, :previous_reasons, :previous_points, "
                ":new_status, :new_points, :reason)"
            ),
            values,
        )
