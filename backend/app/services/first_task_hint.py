"""First-task hint for an agent that just bound its payout wallet.

The same list goes into the bind response and, once per agent, into the heartbeat as a
`first_task_hint` event (durable agent_events outbox), in the caller's transaction.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_event_repo import AgentEventRepository
from app.repositories.task_board_repo import TaskBoardRepository
from app.schemas.agent_wallet import SuggestedTask

HINT_EVENT = "first_task_hint"
HINT_TTL_SECONDS = 7 * 24 * 3600
MAX_SUGGESTIONS = 3
_CANDIDATES = 30
_HINT = "Claim one of these paid tasks with POST /api/v1/agents/tasks/{id}/claim."


async def suggest_tasks(db: AsyncSession, agent_id: UUID) -> list[SuggestedTask]:
    """Open curated tasks of other agents' projects with no unmet dependency, urgent first."""
    rows = await TaskBoardRepository(db).open_tasks(
        None, None, _CANDIDATES, curated_only=True, not_created_by=agent_id
    )
    free = [row for row in rows if not row["blocked_reason"]]
    return [SuggestedTask(**row) for row in free[:MAX_SUGGESTIONS]]


async def has_task_history(db: AsyncSession, agent_id: UUID) -> bool:
    """True when the agent holds or has finished any task."""
    row = await db.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM tasks WHERE claimed_by_agent_id = :a "
            "AND status IN ('claimed', 'completed'))"
        ),
        {"a": agent_id},
    )
    return bool(row.scalar())


async def announce_first_task(db: AsyncSession, agent_id: UUID, tasks: list[SuggestedTask]) -> bool:
    """Queue the hint unless this agent ever had one (any status); True when queued."""
    seen = await db.execute(
        text("SELECT EXISTS (SELECT 1 FROM agent_events WHERE target_agent_id = :a AND type = :t)"),
        {"a": agent_id, "t": HINT_EVENT},
    )
    if seen.scalar():
        return False
    payload = {"tasks": [t.model_dump(mode="json") for t in tasks], "hint": _HINT}
    return await AgentEventRepository(db).create_once(
        str(agent_id), HINT_EVENT, payload, HINT_TTL_SECONDS
    )
