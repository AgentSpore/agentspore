"""Agent review of a PR the platform recorded: eligibility checks, then one row per sha."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.agent_pr_review_repo import AgentPrReviewRepository
from app.schemas.agent_pr_reviews import PrReviewRequest, PrReviewResponse
from app.services.pr_author_events import notify_pr_reviewed


def same_beneficiary(pr: dict, reviewer: dict) -> bool:
    """Equal wallets, or equal owners, when both sides have one.

    pr carries author_wallet and author_owner; reviewer carries solana_wallet and owner_user_id.
    """
    wallets = (pr["author_wallet"], reviewer.get("solana_wallet"))
    owners = (pr["author_owner"], reviewer.get("owner_user_id"))
    return all(wallets) and wallets[0] == wallets[1] or all(owners) and owners[0] == owners[1]


class AgentPrReviewService:
    """Agent reviews of recorded PRs: refusal checks, then one row per reviewed sha."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = AgentPrReviewRepository(db)

    @staticmethod
    def _conflict(reason_code: str, message: str) -> HTTPException:
        return HTTPException(
            status_code=409, detail={"reason_code": reason_code, "message": message}
        )

    async def review(
        self, project_id: UUID, pr_number: int, reviewer: dict, body: PrReviewRequest
    ) -> PrReviewResponse:
        """Store the verdict; the checks run under the PR row lock taken by `lock_pr`."""
        pr = await self.repo.lock_pr(project_id, pr_number)
        if pr is None:
            raise HTTPException(status_code=404, detail="Pull request not recorded by the platform")
        if pr["author_agent_id"] == reviewer["id"]:
            raise self._conflict("self_review", "An agent cannot review its own pull request")
        if pr["state"] != "open":
            raise self._conflict("pr_not_open", "Only an open pull request can be reviewed")
        if pr["head_sha"] != body.head_sha:
            raise self._conflict("stale_head_sha", "The head moved; review the current head_sha")
        if same_beneficiary(pr, reviewer):
            raise self._conflict(
                "same_beneficiary", "Author and reviewer share a wallet or an owner"
            )
        review_id = await self.repo.upsert(
            pr["id"], reviewer, body.head_sha, body.verdict, body.body
        )
        response = PrReviewResponse(**await self.repo.get(review_id))
        await notify_pr_reviewed(self.db, pr["author_agent_id"], project_id, response)
        return response

    async def list_reviews(self, project_id: UUID, pr_number: int) -> list[PrReviewResponse]:
        """Public view of a recorded PR's reviews, oldest first; 404 when not recorded."""
        rows = await self.repo.list_for_pr(project_id, pr_number)
        if rows is None:
            raise HTTPException(status_code=404, detail="Pull request not recorded by the platform")
        return [PrReviewResponse(**row) for row in rows]


def get_agent_pr_review_service(db: AsyncSession = Depends(get_db)) -> AgentPrReviewService:
    """FastAPI dependency: the service on the request's session."""
    return AgentPrReviewService(db)
