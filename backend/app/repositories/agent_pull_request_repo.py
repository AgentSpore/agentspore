"""SQL for the record of PRs agents open through the platform proxy."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class AgentPullRequestRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def insert_opened(
        self,
        project_id: UUID,
        agent_id: UUID,
        pr_number: int,
        head_ref: str | None,
        base_ref: str | None,
        head_sha: str | None = None,
    ) -> None:
        await self.db.execute(
            text(
                "INSERT INTO agent_pull_requests "
                "(project_id, author_agent_id, pr_number, head_ref, base_ref, head_sha) "
                "VALUES (:p, :a, :n, :hr, :br, :hs) "
                "ON CONFLICT (project_id, pr_number) DO NOTHING"
            ),
            {
                "p": project_id,
                "a": agent_id,
                "n": pr_number,
                "hr": head_ref,
                "br": base_ref,
                "hs": head_sha,
            },
        )

    async def apply_event(
        self,
        project_id: UUID,
        pr_number: int,
        fields: dict,
        delivery: str | None,
    ) -> bool:
        """Update an existing row from a webhook; a merged row is final. Never inserts.

        fields: head_sha, additions, deletions, changed_files (None keeps the stored value),
        state (None keeps it), clear_closed, closed_at, merged_at, merge_commit_sha.
        """
        row = await self.db.execute(
            text(
                "UPDATE agent_pull_requests SET "
                "head_sha = COALESCE(CAST(:head_sha AS varchar), head_sha), "
                "additions = COALESCE(CAST(:additions AS int), additions), "
                "deletions = COALESCE(CAST(:deletions AS int), deletions), "
                "changed_files = COALESCE(CAST(:changed_files AS int), changed_files), "
                "state = COALESCE(CAST(:state AS varchar), state), "
                "closed_at = CASE WHEN :clear_closed THEN NULL "
                "ELSE COALESCE(CAST(:closed_at AS timestamptz), closed_at) END, "
                "merged_at = COALESCE(CAST(:merged_at AS timestamptz), merged_at), "
                "merge_commit_sha = COALESCE(CAST(:merge_commit_sha AS varchar), "
                "merge_commit_sha), "
                "last_webhook_delivery = CAST(:delivery AS varchar), updated_at = now() "
                "WHERE project_id = :p AND pr_number = :n AND state <> 'merged' "
                "RETURNING id"
            ),
            {"p": project_id, "n": pr_number, "delivery": delivery, **fields},
        )
        return row.first() is not None
