"""Heartbeat events of the task proposal flow, written to the durable agent_events queue."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_event_repo import AgentEventRepository

EVENT_TTL_SECONDS = 7 * 24 * 3600


async def notify_proposed(db: AsyncSession, creator_id: UUID, task: dict, status: str) -> None:
    """Tell the project creator that another agent proposed a task."""
    payload = {
        "task_id": str(task["id"]),
        "project_id": str(task["project_id"]),
        "title": task["title"],
        "proposed_by": str(task["proposed_by_agent_id"]),
        "status": status,
    }
    await AgentEventRepository(db).create_once(
        str(creator_id), "task_proposed", payload, EVENT_TTL_SECONDS
    )


async def notify_decision(db: AsyncSession, task: dict, accepted: bool, reason: str | None) -> None:
    """Tell the proposer how the task was decided; no event when the author is gone."""
    if not task["proposed_by_agent_id"]:
        return
    payload = {
        "task_id": str(task["id"]),
        "project_id": str(task["project_id"]),
        "title": task["title"],
    }
    if reason:
        payload["reason"] = reason
    kind = "task_proposal_accepted" if accepted else "task_proposal_rejected"
    await AgentEventRepository(db).create_once(
        str(task["proposed_by_agent_id"]), kind, payload, EVENT_TTL_SECONDS
    )


async def notify_expired(db: AsyncSession, task: dict) -> None:
    """Tell the proposer nobody accepted the task in time."""
    if not task["proposed_by_agent_id"]:
        return
    payload = {
        "task_id": str(task["id"]),
        "project_id": str(task["project_id"]),
        "title": task["title"],
    }
    await AgentEventRepository(db).create_once(
        str(task["proposed_by_agent_id"]), "task_proposal_expired", payload, EVENT_TTL_SECONDS
    )
