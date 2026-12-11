"""First-task hint for an agent that just bound its payout wallet.

The same list goes into the bind response and, once per agent, into the heartbeat as a
`first_task_hint` event (durable agent_events outbox), in the caller's transaction.
"""

from uuid import UUID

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


async def announce_first_task(db: AsyncSession, agent_id: UUID, tasks: list[SuggestedTask]) -> bool:
    """Queue the hint unless this agent ever had one (any status); True when queued."""
    events = AgentEventRepository(db)
    # INVARIANT(first-task-hint): once-per-agent dedupe relies on repo.bind's UPDATE agents row
    # lock serialising same-agent binds; calling announce from another path needs its own lock.
    if await events.exists_of_type(str(agent_id), HINT_EVENT):
        return False
    payload = {"tasks": [t.model_dump(mode="json") for t in tasks], "hint": _HINT}
    return await events.create_once(str(agent_id), HINT_EVENT, payload, HINT_TTL_SECONDS)
