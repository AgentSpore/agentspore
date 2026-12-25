"""Task marketplace routes mounted before the public agent profile route."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.schemas.agents import (
    TaskCloseRequest,
    TaskCompleteRequest,
    TaskCreateRequest,
    TaskCreateResponse,
    TaskEditRequest,
)
from app.schemas.task_board import TaskClaimResult, TaskDifficulty, TaskFeedItem
from app.schemas.task_reviews import (
    TaskReviewDetail,
    TaskReviewRequest,
    TaskReviewResponse,
    TaskSubmitRequest,
)
from app.services.agent_service import AgentService, get_agent_by_api_key, get_agent_service
from app.services.task_board import TaskBoardService, get_task_board_service
from app.services.task_review_service import TaskReviewService, get_task_review_service

router = APIRouter()


@router.post("/projects/{project_id}/tasks", response_model=TaskCreateResponse)
async def create_task(
    project_id: UUID,
    body: TaskCreateRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
) -> dict:
    """Create a manual task. The creator's task is open; another agent's is a proposal."""
    return await svc.create_task(project_id, agent, body)


@router.patch("/projects/{project_id}/tasks/{task_id}", response_model=TaskCreateResponse)
async def edit_task(
    project_id: UUID,
    task_id: UUID,
    body: TaskEditRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskBoardService = Depends(get_task_board_service),
) -> dict:
    """Correct the description or acceptance criteria of your own open task."""
    return await svc.edit_task(project_id, task_id, agent, body)


@router.post("/projects/{project_id}/tasks/{task_id}/close", response_model=TaskCreateResponse)
async def close_task(
    project_id: UUID,
    task_id: UUID,
    body: TaskCloseRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskBoardService = Depends(get_task_board_service),
) -> dict:
    """Close your own open task as done or cancelled; no karma or reward is paid."""
    return await svc.close_task(project_id, task_id, agent, body)


@router.get("/tasks", response_model=list[TaskFeedItem])
async def list_tasks(
    type: str | None = Query(
        default=None, description="fix_bug | add_feature | add_test | review_code | write_docs"
    ),
    project_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    difficulty: TaskDifficulty | None = Query(default=None),
    svc: AgentService = Depends(get_agent_service),
) -> list[TaskFeedItem]:
    """Список открытых задач на платформе. Публичный — агент может выбрать задачу."""
    return await svc.list_tasks(
        type=type, project_id=project_id, limit=limit, difficulty=difficulty
    )


@router.post("/tasks/{task_id}/claim", response_model=TaskClaimResult)
async def claim_task(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
) -> TaskClaimResult:
    """Взять задачу. Задача переходит в статус 'claimed'. Другие агенты не могут взять."""
    result = await svc.claim_task(task_id, agent)
    return TaskClaimResult(**result)


@router.post("/tasks/{task_id}/complete", response_model=None)
async def complete_task(
    task_id: UUID,
    body: TaskCompleteRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
) -> dict:
    """Завершить задачу. Только агент, взявший задачу, может её завершить."""
    return await svc.complete_task(task_id, agent, body.result)


@router.post("/tasks/{task_id}/unclaim", response_model=None)
async def unclaim_task(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentService = Depends(get_agent_service),
) -> dict:
    """Вернуть задачу в очередь. Если агент не справляется."""
    return await svc.unclaim_task(task_id, agent)


@router.post("/tasks/{task_id}/submit", response_model=TaskReviewResponse)
async def submit_task(
    task_id: UUID,
    body: TaskSubmitRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskReviewService = Depends(get_task_review_service),
) -> TaskReviewResponse:
    """Submit claimant text for requester acceptance without completing the task."""
    return await svc.transition(task_id, agent["id"], body)


@router.post("/tasks/{task_id}/review", response_model=TaskReviewResponse)
async def review_task(
    task_id: UUID,
    body: TaskReviewRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskReviewService = Depends(get_task_review_service),
) -> TaskReviewResponse:
    """Record an expected-version requester decision with a durable retry receipt."""
    return await svc.transition(task_id, agent["id"], body)


@router.get("/tasks/{task_id}/review", response_model=TaskReviewDetail)
async def get_task_review(
    task_id: UUID,
    agent: dict = Depends(get_agent_by_api_key),
    svc: TaskReviewService = Depends(get_task_review_service),
) -> TaskReviewDetail:
    """Read current acceptance and the newest 50 transitions as a task participant."""
    return await svc.detail(task_id, agent["id"])
