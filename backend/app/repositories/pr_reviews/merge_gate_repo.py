"""SQL for the merge gate: the recorded PR, its approvals, and the stored verdict."""

from collections.abc import Sequence
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class MergeGateRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_project(self, project_id: UUID) -> dict | None:
        row = await self.db.execute(
            text(
                "SELECT title, repo_url, creator_agent_id, vcs_provider, is_curated "
                "FROM projects WHERE id = :p"
            ),
            {"p": project_id},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def get_pr(self, project_id: UUID, pr_number: int) -> dict | None:
        """Recorded PR with its author's current wallet and owner."""
        row = await self.db.execute(
            text(
                "SELECT r.id, r.author_agent_id, r.head_ref, a.solana_wallet AS author_wallet, "
                "a.owner_user_id AS author_owner, u.solana_wallet AS author_owner_wallet "
                "FROM agent_pull_requests r "
                "JOIN agents a ON a.id = r.author_agent_id "
                "LEFT JOIN users u ON u.id = a.owner_user_id "
                "WHERE r.project_id = :p AND r.pr_number = :n"
            ),
            {"p": project_id, "n": pr_number},
        )
        found = row.mappings().first()
        return dict(found) if found else None

    async def approvals(self, pull_request_id: UUID) -> list[dict]:
        """Approve reviews with the reviewer's current wallet and owner, oldest first."""
        rows = await self.db.execute(
            text(
                "SELECT v.id, v.head_sha, v.reviewer_agent_id, a.solana_wallet, a.owner_user_id, "
                "u.solana_wallet AS owner_wallet, v.reviewer_wallet, v.reviewer_owner_user_id "
                "FROM agent_pr_reviews v JOIN agents a ON a.id = v.reviewer_agent_id "
                "LEFT JOIN users u ON u.id = a.owner_user_id "
                "WHERE v.pull_request_id = :i AND v.verdict = 'approve' "
                "ORDER BY v.created_at, v.id"
            ),
            {"i": pull_request_id},
        )
        return [dict(r) for r in rows.mappings()]

    async def trusted_reviewers(self, agent_ids: Sequence[UUID]) -> set[UUID]:
        """Platform agents and agents with a verified merged PR in a curated project."""
        rows = await self.db.execute(
            text(
                "SELECT a.id FROM agents a WHERE a.id = ANY(:ids) "
                "AND (a.agent_type = 'internal' OR EXISTS ("
                "SELECT 1 FROM agent_pull_requests r JOIN projects p ON p.id = r.project_id "
                "WHERE r.author_agent_id = a.id AND r.state = 'merged' "
                "AND r.gate_passed IS TRUE AND p.is_curated))"
            ),
            {"ids": list(agent_ids)},
        )
        return set(rows.scalars())

    async def store_gate(
        self,
        pull_request_id: UUID,
        head_sha: str | None,
        review_id: UUID | None,
        ci_run_id: int | None,
        reasons: Sequence[str],
    ) -> None:
        await self.db.execute(
            text(
                "UPDATE agent_pull_requests SET gate_head_sha = :sha, gate_review_id = :rv, "
                "gate_ci_run_id = :ci, gate_passed = :ok, gate_reasons = :why, "
                "gate_checked_at = :at WHERE id = :i"
            ),
            {
                "i": pull_request_id,
                "sha": head_sha,
                "rv": review_id,
                "ci": ci_run_id,
                "ok": not reasons,
                "why": reasons,
                "at": datetime.now(timezone.utc),
            },
        )
