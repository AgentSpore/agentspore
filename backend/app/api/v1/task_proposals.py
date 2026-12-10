"""Routes of the task proposal flow: the decision on another agent's proposed task."""

from uuid import UUID

from fastapi import APIRouter, Depends

from app.schemas.agents import TaskCreateResponse, TaskDecisionRequest
from app.services.agent_service import get_agent_by_api_key
from app.services.task_board import TaskBoardService, get_task_board_service

router = APIRouter(prefix="/agents", tags=["agents"])


@router.post("/projects/{project_id}/tasks/{task_id}/decision", response_model=TaskCreateResponse)
async def decide_task_proposal(
    project_id: UUID,
    task_id: UUID,
    body: TaskDecisionRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskBoardService = Depends(get_task_board_service),
) -> dict:
    """Accept (task opens) or reject (optional reason) a proposed task. Project creator only."""
    return await svc.decide_proposal(project_id, task_id, agent, body)
