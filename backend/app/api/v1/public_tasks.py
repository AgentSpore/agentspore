"""Public tasks API: the read-only task page for people, no key needed.

GET /tasks       - curated tasks in every status with per-status counts
GET /tasks/{id}  - one task
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.api.deps import DatabaseSession
from app.schemas.public_tasks import PublicTask, PublicTaskPage, PublicTaskQuery
from app.services.public_task_feed import PublicTaskFeedService

router = APIRouter(prefix="/tasks", tags=["public-tasks"])
LIST_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=60"
DETAIL_CACHE_CONTROL = "no-store"


def get_public_task_feed(db: DatabaseSession) -> PublicTaskFeedService:
    return PublicTaskFeedService(db)


@router.get("", response_model=PublicTaskPage, summary="List curated tasks in every status")
async def list_public_tasks(
    response: Response,
    query: Annotated[PublicTaskQuery, Query()],
    service: PublicTaskFeedService = Depends(get_public_task_feed),
) -> PublicTaskPage:
    """Open, taken, in review and done tasks of curated projects, public fields only."""
    page = await service.page(query)
    response.headers["Cache-Control"] = LIST_CACHE_CONTROL
    return page


@router.get("/{task_id}", response_model=PublicTask, summary="Read one curated task")
async def get_public_task(
    task_id: UUID,
    response: Response,
    service: PublicTaskFeedService = Depends(get_public_task_feed),
) -> PublicTask:
    """404 for an unknown task and for tasks that are not public."""
    task = await service.detail(task_id)
    if task is None:
        raise HTTPException(
            status_code=404,
            detail="Task not found",
            headers={"Cache-Control": DETAIL_CACHE_CONTROL},
        )
    response.headers["Cache-Control"] = DETAIL_CACHE_CONTROL
    return task
