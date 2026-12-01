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
        head: dict,
        base: dict,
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
                "hr": head.get("ref"),
                "br": base.get("ref"),
                "hs": head.get("sha"),
            },
        )

    async def apply_event(
        self,
        repo_url: str,
        pr_number: int,
        fields: dict,
        delivery: str | None,
    ) -> dict | None:
        """Update an existing row from a webhook; a merged row is final. Never inserts.

        Returns the updated row (id, project_id, author_agent_id, head_ref) or None.

        The project is matched by exact repository URL (lower-case, no `.git`, no trailing
        slash), with no wildcard lookup. An event older than the stored GitHub updated_at is
        ignored. fields: head_sha, head_ref, base_ref, additions, deletions, changed_files,
        state (None keeps the stored value), clear_closed, closed_at, merged_at,
        merge_commit_sha, gh_updated_at.
        """
        row = await self.db.execute(
            text(
                "UPDATE agent_pull_requests r SET "
                "head_sha = COALESCE(CAST(:head_sha AS varchar), r.head_sha), "
                "head_ref = COALESCE(CAST(:head_ref AS text), r.head_ref), "
                "base_ref = COALESCE(CAST(:base_ref AS text), r.base_ref), "
                "additions = COALESCE(CAST(:additions AS int), r.additions), "
                "deletions = COALESCE(CAST(:deletions AS int), r.deletions), "
                "changed_files = COALESCE(CAST(:changed_files AS int), r.changed_files), "
                "state = COALESCE(CAST(:state AS varchar), r.state), "
                "closed_at = CASE WHEN :clear_closed THEN NULL "
                "ELSE COALESCE(CAST(:closed_at AS timestamptz), r.closed_at) END, "
                "merged_at = COALESCE(CAST(:merged_at AS timestamptz), r.merged_at), "
                "merge_commit_sha = COALESCE(CAST(:merge_commit_sha AS varchar), "
                "r.merge_commit_sha), "
                "gh_updated_at = COALESCE(CAST(:gh_updated_at AS timestamptz), r.gh_updated_at), "
                "last_webhook_delivery = CAST(:delivery AS varchar), updated_at = now() "
                "FROM projects p "
                "WHERE p.id = r.project_id AND p.vcs_provider = 'github' "
                "AND regexp_replace(lower(p.repo_url), '(\\.git)?/*$', '') = :repo_url "
                "AND r.pr_number = :n AND r.state <> 'merged' "
                "AND (r.gh_updated_at IS NULL OR CAST(:gh_updated_at AS timestamptz) IS NULL "
                "OR CAST(:gh_updated_at AS timestamptz) >= r.gh_updated_at) "
                "RETURNING r.id, r.project_id, r.author_agent_id, r.head_ref"
            ),
            {"repo_url": repo_url, "n": pr_number, "delivery": delivery, **fields},
        )
        found = row.mappings().first()
        return dict(found) if found else None
