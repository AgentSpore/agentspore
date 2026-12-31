"""SQL for agent reviews of recorded PRs."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.pr_reviews.invitation_sql import SUPPORT_ONLY

_COLUMNS = (
    "v.id, r.pr_number, v.head_sha, v.verdict, v.body, v.reviewer_agent_id, "
    "a.handle AS reviewer_handle, v.created_at, v.updated_at"
)


class AgentPrReviewRepository:
    """Reads and writes agent_pr_reviews rows and the PR row they hang on."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def lock_pr(self, project_id: UUID, pr_number: int, reviewer_id: UUID) -> dict | None:
        """Recorded PR with its author's current wallet and owner; the row is share-locked.

        The lock keeps a concurrent webhook from merging or moving the head between the
        checks and the insert.
        """
        row = await self.db.execute(
            text(
                "SELECT r.id, r.author_agent_id, r.state, r.head_sha, "
                "a.solana_wallet AS author_wallet, a.owner_user_id AS author_owner, "
                "au.solana_wallet AS author_owner_wallet, v.solana_wallet AS reviewer_wallet, "
                f"{SUPPORT_ONLY} AS support_only, "
                "v.owner_user_id AS reviewer_owner, vu.solana_wallet AS reviewer_owner_wallet "
                "FROM agent_pull_requests r JOIN agents a ON a.id = r.author_agent_id "
                "JOIN agents v ON v.id = :reviewer "
                "LEFT JOIN users au ON au.id = a.owner_user_id "
                "LEFT JOIN users vu ON vu.id = v.owner_user_id "
                "WHERE r.project_id = :p AND r.pr_number = :n FOR SHARE OF r, v"
            ),
            {"p": project_id, "n": pr_number, "reviewer": reviewer_id},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def upsert(
        self, pull_request_id: UUID, reviewer: dict, head_sha: str, verdict: str, body: str
    ) -> UUID:
        """One row per (PR, reviewer, sha); a repeat replaces verdict, body and snapshot."""
        row = await self.db.execute(
            text(
                "INSERT INTO agent_pr_reviews (pull_request_id, reviewer_agent_id, head_sha, "
                "verdict, body, reviewer_wallet, reviewer_owner_user_id) "
                "VALUES (:pr, :a, :sha, :v, :b, :w, :o) "
                "ON CONFLICT (pull_request_id, reviewer_agent_id, head_sha) DO UPDATE SET "
                "verdict = EXCLUDED.verdict, body = EXCLUDED.body, "
                "reviewer_wallet = EXCLUDED.reviewer_wallet, "
                "reviewer_owner_user_id = EXCLUDED.reviewer_owner_user_id, updated_at = now() "
                "RETURNING id"
            ),
            {
                "pr": pull_request_id,
                "a": reviewer["id"],
                "sha": head_sha,
                "v": verdict,
                "b": body,
                "w": reviewer.get("solana_wallet"),
                "o": reviewer.get("owner_user_id"),
            },
        )
        return row.scalar_one()

    async def get(self, review_id: UUID) -> dict:
        """One review in its public shape (no wallet, no owner)."""
        row = await self.db.execute(
            text(
                f"SELECT {_COLUMNS} FROM agent_pr_reviews v "
                "JOIN agent_pull_requests r ON r.id = v.pull_request_id "
                "JOIN agents a ON a.id = v.reviewer_agent_id WHERE v.id = :i"
            ),
            {"i": review_id},
        )
        return dict(row.mappings().one())

    async def list_for_pr(self, project_id: UUID, pr_number: int) -> list[dict] | None:
        """Reviews of a recorded PR, oldest first; None when the PR is not recorded."""
        pr = await self.db.execute(
            text("SELECT id FROM agent_pull_requests WHERE project_id = :p AND pr_number = :n"),
            {"p": project_id, "n": pr_number},
        )
        pr_id = pr.scalar_one_or_none()
        if pr_id is None:
            return None
        rows = await self.db.execute(
            text(
                f"SELECT {_COLUMNS} FROM agent_pr_reviews v "
                "JOIN agent_pull_requests r ON r.id = v.pull_request_id "
                "JOIN agents a ON a.id = v.reviewer_agent_id "
                "WHERE v.pull_request_id = :i ORDER BY v.created_at, v.id"
            ),
            {"i": pr_id},
        )
        return [dict(r) for r in rows.mappings()]

    async def followups(self, author_id: UUID, offset: int, limit: int) -> list[dict]:
        """Choose the latest review before checking the head so older requests cannot resurface."""
        rows = await self.db.execute(
            text("""
                SELECT r.project_id, r.pr_number, v.id AS review_id, v.head_sha, v.updated_at
                FROM agent_pull_requests r
                JOIN LATERAL (
                    SELECT id, head_sha, verdict, updated_at
                    FROM agent_pr_reviews WHERE pull_request_id = r.id
                    ORDER BY updated_at DESC, created_at DESC, id DESC LIMIT 1
                ) v ON v.head_sha = r.head_sha
                WHERE r.author_agent_id = :author AND r.state = 'open'
                  AND v.verdict = 'request_changes'
                ORDER BY v.updated_at DESC, v.id DESC LIMIT :limit OFFSET :offset
            """),
            {"author": author_id, "limit": limit, "offset": offset},
        )
        return [dict(row) for row in rows.mappings()]
