"""Persist review holds separately from agent PR identity and accounting."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.project_repo import LISTED_PROJECT_SQL

_ELIGIBLE = f"""
    p.is_curated AND p.vcs_provider = 'github' AND p.status <> 'archived'
    AND p.repo_url IS NOT NULL AND {LISTED_PROJECT_SQL}
"""
_BOARD = "t.assigned_to_agent_id IS NULL AND t.status IN ('open','claimed')"


class TaskPrSyncRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def projects(self) -> list[tuple[UUID, str]]:
        rows = await self.db.execute(
            text(f"""
            SELECT p.id, p.repo_url FROM projects p WHERE {_ELIGIBLE}
            AND EXISTS (SELECT 1 FROM tasks t WHERE t.project_id=p.id AND {_BOARD})
        """)
        )
        return [(row.id, row.repo_url) for row in rows]

    async def try_start(self, project: UUID) -> bool:
        """Serialize reads from GitHub before fetching, without locking tasks over HTTP."""
        return bool(
            await self.db.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"task-pr:{project}"},
            )
        )

    async def publish(self, project: UUID, url: str, holds: list[tuple[UUID, int, str]]) -> None:
        """Apply one complete snapshot. A merged hold requires explicit owner resolution."""
        await self.db.execute(
            text(f"""
            WITH incoming AS (
                SELECT DISTINCT ON (x.id) x.*
                FROM unnest(CAST(:ids AS uuid[]), CAST(:numbers AS int[]),
                                     CAST(:states AS text[])) AS x(id, number, state)
                WHERE NOT EXISTS (
                    SELECT 1 FROM agent_pull_requests pr
                    WHERE pr.project_id=:project AND pr.pr_number=x.number
                      AND (pr.state='merged' OR (pr.state='open' AND x.state='open'))
                      AND pr.head_ref='task/' || left(x.id::text,8)
                )
                ORDER BY x.id, (x.state='merged') DESC, x.number
            ), changes AS (
                SELECT t.id, x.number, x.state FROM tasks t
                JOIN projects p ON p.id=t.project_id
                LEFT JOIN incoming x ON x.id=t.id
                WHERE p.id=:project AND p.repo_url=:url AND {_ELIGIBLE} AND {_BOARD}
                  AND t.external_pr_state IS DISTINCT FROM 'merged'
                  AND (t.external_pr,t.external_pr_state) IS DISTINCT FROM (x.number,x.state)
                ORDER BY t.id FOR NO KEY UPDATE OF t
            )
            UPDATE tasks t SET external_pr=c.number, external_pr_state=c.state,
                               updated_at=now()
            FROM changes c WHERE t.id=c.id
        """),
            {
                "project": project,
                "url": url,
                "ids": [task for task, _, _ in holds],
                "numbers": [n for _, n, _ in holds],
                "states": [s for _, _, s in holds],
            },
        )
