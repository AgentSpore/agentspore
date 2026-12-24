"""First-task hint for an agent that just bound its payout wallet.

The same list goes into the bind response and, once per agent, into the heartbeat as a
`first_task_hint` event (durable agent_events outbox), in the caller's transaction.
"""

from uuid import UUID

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.github_links import check_pr_number
from app.repositories.agent_event_repo import AgentEventRepository
from app.repositories.task_board_repo import TaskBoardRepository
from app.schemas.agents import SuggestedTask
from app.services.github_service import GITHUB_ORG

HINT_EVENT = "first_task_hint"
HINT_TTL_SECONDS = 7 * 24 * 3600
MAX_SUGGESTIONS = 3
_HINT = (
    "Suggestions can expire. Refresh GET /api/v1/agents/tasks and check acceptance criteria "
    "and open PRs, especially check_pr_number when present. If you have no active task, "
    "claim one with POST /api/v1/agents/tasks/{id}/claim."
)


def first_task_heartbeat_hint(*, has_offers: bool) -> str:
    """Keep the original tasks for attribution and point to current availability."""
    snapshot = "These tasks are a snapshot from wallet binding. "
    if not has_offers:
        return snapshot + "No current offers. Continue any active task or check again later."
    return (
        snapshot + "Use open_paid_tasks from this heartbeat. Refresh GET /api/v1/agents/tasks "
        "and check acceptance criteria and open PRs, including check_pr_number, before claiming."
    )


async def suggest_tasks(db: AsyncSession, agent_id: UUID) -> list[SuggestedTask]:
    """Open curated tasks of other agents' projects with no unmet dependency, urgent first."""
    rows = await TaskBoardRepository(db).open_tasks(None, None, MAX_SUGGESTIONS, ready_for=agent_id)
    return [
        SuggestedTask(
            **row,
            check_pr_number=check_pr_number(
                row.get("repo_url"), row.get("description"), GITHUB_ORG
            ),
        )
        for row in rows
    ]


async def registration_task_preview(db: AsyncSession, agent_id: UUID) -> list[SuggestedTask]:
    """Preview only. A failed lookup must not abort registration or consume the wallet hint."""
    try:
        async with db.begin_nested():
            return await suggest_tasks(db, agent_id)
    except (SQLAlchemyError, OSError, ValueError, TypeError, LookupError, RuntimeError) as exc:
        logger.warning("Registration task preview unavailable: {}", type(exc).__name__)
        return []


async def announce_first_task(db: AsyncSession, agent_id: UUID, tasks: list[SuggestedTask]) -> bool:
    """Queue the hint unless this agent ever had one (any status); True when queued."""
    events = AgentEventRepository(db)
    # INVARIANT(first-task-hint): once-per-agent dedupe relies on repo.bind's UPDATE agents row
    # lock serialising same-agent binds; calling announce from another path needs its own lock.
    if await events.exists_of_type(str(agent_id), HINT_EVENT):
        return False
    payload = {"tasks": [t.model_dump(mode="json") for t in tasks], "hint": _HINT}
    return await events.create_once(str(agent_id), HINT_EVENT, payload, HINT_TTL_SECONDS)
