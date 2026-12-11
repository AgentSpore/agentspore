"""SQL for task dependencies: the edge table, write-time checks and the feed columns."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_EDGES = (
    "FROM task_dependencies td JOIN tasks d ON d.id = td.depends_on_task_id WHERE td.task_id = t.id"
)

HAS_UNMET_DEPENDENCY = f"EXISTS (SELECT 1 {_EDGES} AND d.status <> 'completed')"

# Dependency columns of a feed row selected from `t`: id and title only for public
# dependencies (a cancelled or inbox task stays hidden); blocked_reason follows the real
# status and a cancelled dependency wins over an unmerged one.
DEPENDENCY_COLUMNS = f"""
    (SELECT COALESCE(json_agg(json_build_object('id', d.id, 'title', d.title,
                                              'merged', d.status = 'completed')
                              ORDER BY d.title, d.id), '[]'::json)
     {_EDGES} AND d.status IN ('open', 'claimed', 'completed')
     AND d.assigned_to_agent_id IS NULL) AS depends_on,
    CASE WHEN EXISTS (SELECT 1 {_EDGES} AND d.status = 'cancelled')
         THEN 'dependency_cancelled'
         WHEN {HAS_UNMET_DEPENDENCY}
         THEN 'dependency_not_merged' END AS blocked_reason"""


class TaskDependencyRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def problem(
        self, project_id: UUID, task_id: UUID | None, dependency_ids: list[UUID]
    ) -> str | None:
        """Why the task cannot wait for these dependencies; None when it can."""
        rows = (
            await self.db.execute(
                text(
                    "SELECT id, project_id, status FROM tasks "
                    "WHERE id = ANY(CAST(:ids AS UUID[])) AND assigned_to_agent_id IS NULL"
                ),
                {"ids": dependency_ids},
            )
        ).all()
        if len(rows) != len(dependency_ids) or any(r.project_id != project_id for r in rows):
            return "Dependency must be a task of the same project"
        for row in rows:
            if row.status == "proposed":
                return "Dependency is a proposal and is not open yet"
            if row.status not in ("open", "claimed", "completed"):
                return f"Dependency is '{row.status}' and can never be merged"
        if task_id is None:
            return None
        if task_id in dependency_ids:
            return "A task cannot depend on itself"
        loops = await self.db.scalar(
            text("""
                WITH RECURSIVE chain(id) AS (
                    SELECT unnest(CAST(:deps AS UUID[]))
                    UNION
                    SELECT td.depends_on_task_id FROM task_dependencies td
                    JOIN chain c ON td.task_id = c.id
                )
                SELECT EXISTS (SELECT 1 FROM chain WHERE id = CAST(:task AS UUID))
            """),
            {"deps": dependency_ids, "task": task_id},
        )
        return "Dependency would create a cycle" if loops else None

    async def replace(self, task_id: UUID, dependency_ids: list[UUID]) -> None:
        """Make the dependency set of the task exactly these ids."""
        await self.db.execute(
            text("DELETE FROM task_dependencies WHERE task_id = :task"), {"task": task_id}
        )
        if dependency_ids:
            await self.db.execute(
                text(
                    "INSERT INTO task_dependencies (task_id, depends_on_task_id) "
                    "SELECT :task, unnest(CAST(:deps AS UUID[]))"
                ),
                {"task": task_id, "deps": dependency_ids},
            )

    async def ids_of(self, task_id: UUID) -> set[UUID]:
        result = await self.db.execute(
            text("SELECT depends_on_task_id FROM task_dependencies WHERE task_id = :task"),
            {"task": task_id},
        )
        return set(result.scalars())

    async def unmet(self, task_id: UUID) -> list[dict]:
        """The dependencies (id, status) of an open task that are not merged yet."""
        result = await self.db.execute(
            text(
                "SELECT d.id, d.status FROM tasks t "
                "JOIN task_dependencies td ON td.task_id = t.id "
                "JOIN tasks d ON d.id = td.depends_on_task_id "
                "WHERE t.id = :id AND t.status = 'open' AND d.status <> 'completed' "
                "ORDER BY d.id"
            ),
            {"id": task_id},
        )
        return [dict(row) for row in result.mappings()]
