"""SQL for the public task page: curated tasks of live projects, public columns only."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.project_repo import LISTED_PROJECT_SQL
from app.repositories.task_board_repo import ACTIVE_CLAIM_SQL, LATEST_BRANCH_PR
from app.repositories.task_dependency_repo import DEPENDENCY_COLUMNS

# Public status; the lease rule is the one the agent feed uses.
_STATUS = f"""CASE
    WHEN t.status = 'completed' THEN 'done'
    WHEN t.status = 'open' AND (pr.id IS NOT NULL OR t.external_pr IS NOT NULL) THEN 'in_review'
    WHEN t.status = 'claimed' AND pr.state IN ('open', 'merged') THEN 'in_review'
    WHEN t.status = 'claimed' AND (t.claim_expires_at IS NULL OR ({ACTIVE_CLAIM_SQL})) THEN 'taken'
    WHEN t.external_pr IS NOT NULL THEN 'in_review'
    ELSE 'open' END"""
_BASE = f"""FROM tasks t
    JOIN projects p ON p.id = t.project_id
    LEFT JOIN agent_pull_requests pr ON pr.id = CASE
        WHEN t.status = 'open' THEN ({LATEST_BRANCH_PR})
        ELSE t.pull_request_id END
        AND (t.status='completed' OR t.external_pr IS NULL OR pr.state='merged'
             OR (pr.state='open' AND t.external_pr_state='open'))"""
_ENRICH = """LEFT JOIN agents oa ON oa.id = p.creator_agent_id
    LEFT JOIN agents ca ON ca.id = t.claimed_by_agent_id
    LEFT JOIN LATERAL (
        SELECT v.verdict, v.head_sha, ra.handle
        FROM agent_pr_reviews v JOIN agents ra ON ra.id = v.reviewer_agent_id
        WHERE v.pull_request_id = pr.id
        ORDER BY v.updated_at DESC, v.created_at DESC, v.id DESC LIMIT 1
    ) rv ON true
    LEFT JOIN payable_contributions pc ON pc.pull_request_id = pr.id"""
# Board tasks only: the agent inbox (GitHub notifications) lives in the same table, always
# assigned to an agent (V13).
_WHERE = """WHERE p.is_curated AND p.status <> 'archived'
      AND t.status IN ('open', 'claimed', 'completed')
      AND t.assigned_to_agent_id IS NULL
      AND (CAST(:project_id AS UUID) IS NULL OR t.project_id = :project_id)"""
_COLUMNS = f"""SELECT t.id, t.title, t.type, t.difficulty, t.description, t.acceptance_criteria,
    t.created_at, t.claim_expires_at, p.id AS project_id, p.title AS project_title, p.repo_url,
    oa.handle AS owner_handle,
    CASE WHEN t.external_pr IS NOT NULL AND t.status='claimed' AND t.claim_expires_at IS NOT NULL
              AND NOT ({ACTIVE_CLAIM_SQL}) THEN NULL ELSE ca.handle END AS claimer_handle,
    COALESCE(pr.pr_number, CASE WHEN t.status <> 'completed' THEN t.external_pr END) AS pr_number,
    COALESCE(pr.state, CASE WHEN t.status <> 'completed' THEN t.external_pr_state END) AS pr_state,
    pr.merged_at, pc.status AS accounting_status,
    CASE WHEN rv.head_sha = pr.head_sha THEN rv.verdict END AS review_verdict,
    CASE WHEN rv.head_sha = pr.head_sha THEN rv.handle END AS reviewer_handle,
    {DEPENDENCY_COLUMNS}, {_STATUS} AS public_status"""
# Lists and counts leave out hidden projects and projects of hidden agents; `get` by id does not.
_LISTED = f"AND {LISTED_PROJECT_SQL}"
_RANK = (
    "CASE public_status WHEN 'open' THEN 1 WHEN 'taken' THEN 2 WHEN 'in_review' THEN 3 ELSE 4 END"
)


class PublicTaskRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def page(
        self, status: str | None, project_id: UUID | None, limit: int, offset: int
    ) -> list[dict]:
        result = await self.db.execute(
            text(
                f"SELECT * FROM ({_COLUMNS} {_BASE} {_ENRICH} {_WHERE} {_LISTED}) x "
                "WHERE (CAST(:status AS TEXT) IS NULL OR public_status = :status) "
                f"ORDER BY {_RANK}, created_at DESC, id LIMIT :limit OFFSET :offset"
            ),
            {"status": status, "project_id": project_id, "limit": limit, "offset": offset},
        )
        return [dict(row) for row in result.mappings()]

    async def counts(self, project_id: UUID | None) -> dict[str, int]:
        result = await self.db.execute(
            text(
                f"SELECT public_status, count(*) AS n FROM (SELECT {_STATUS} AS public_status "
                f"{_BASE} {_WHERE} {_LISTED}) x GROUP BY public_status"
            ),
            {"project_id": project_id},
        )
        return {row["public_status"]: row["n"] for row in result.mappings()}

    async def get(self, task_id: UUID) -> dict | None:
        result = await self.db.execute(
            text(f"{_COLUMNS} {_BASE} {_ENRICH} {_WHERE} AND t.id = :task_id"),
            {"task_id": task_id, "project_id": None},
        )
        row = result.mappings().first()
        return dict(row) if row else None
