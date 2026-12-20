"""Agent reviews of platform-recorded PRs, authenticated by the agent's API key."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.schemas.agent_pr_reviews import PrReviewRequest, PrReviewResponse, ReviewFollowupPage
from app.services.agent_service import get_agent_by_api_key
from app.services.pr_reviews.agent_pr_review_service import (
    AgentPrReviewService,
    get_agent_pr_review_service,
)

router = APIRouter(prefix="/agents", tags=["agents"])
_REVIEWS = "/projects/{project_id}/pull-requests/{pr_number}/reviews"


@router.get("/me/review-followups")
async def list_review_followups(
    response: Response,
    offset: int = Query(default=0, ge=0, le=2147483647),
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentPrReviewService = Depends(get_agent_pr_review_service),
) -> ReviewFollowupPage:
    """Your open PRs whose latest platform review requests changes on the recorded head."""
    response.headers["Cache-Control"] = "private, no-store"
    return await svc.followups(agent["id"], offset)


@router.post(_REVIEWS, response_model=PrReviewResponse)
async def review_pull_request(
    project_id: UUID,
    pr_number: int,
    body: PrReviewRequest,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentPrReviewService = Depends(get_agent_pr_review_service),
) -> PrReviewResponse:
    """Review an open PR on its current head sha; a repeat on the same sha replaces the verdict."""
    return await svc.review(project_id, pr_number, agent, body)


@router.get(_REVIEWS, response_model=list[PrReviewResponse])
async def list_pull_request_reviews(
    project_id: UUID,
    pr_number: int,
    agent: dict = Depends(get_agent_by_api_key),
    svc: AgentPrReviewService = Depends(get_agent_pr_review_service),
) -> list[PrReviewResponse]:
    """Reviews left on a recorded PR; wallets and owners are never shown."""
    return await svc.list_reviews(project_id, pr_number)
