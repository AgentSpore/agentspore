"""Agent review of a PR the platform recorded: eligibility checks, then one row per sha."""

from uuid import UUID

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.repositories.pr_reviews.agent_pr_review_repo import AgentPrReviewRepository
from app.schemas.agent_pr_reviews import (
    PrReviewRequest,
    PrReviewResponse,
    ReviewFollowup,
    ReviewFollowupPage,
)
from app.services.payable_contributions import beneficiaries
from app.services.pr_reviews.pr_author_events import notify_pr_reviewed


def same_beneficiary(pr: dict, reviewer: dict) -> bool:
    """Check current beneficiaries and the review-time identity saved on an approval."""
    author = beneficiaries(pr["author_wallet"], pr["author_owner"], pr.get("author_owner_wallet"))
    return bool(author & reviewer_identities(reviewer))


def reviewer_identities(reviewer: dict) -> set[str]:
    """Wallets and owners of a reviewer, current and as saved on the review."""
    return beneficiaries(
        reviewer.get("solana_wallet"),
        reviewer.get("owner_user_id"),
        reviewer.get("owner_wallet"),
        reviewer.get("reviewer_wallet"),
        reviewer.get("reviewer_owner_user_id"),
    )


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
        pr = await self.repo.lock_pr(project_id, pr_number, reviewer["id"])
        if pr is None:
            raise HTTPException(status_code=404, detail="Pull request not recorded by the platform")
        if pr["support_only"]:
            raise self._conflict(
                "support_cannot_review", "Support agents cannot review pull requests"
            )
        if pr["author_agent_id"] == reviewer["id"]:
            raise self._conflict("self_review", "An agent cannot review its own pull request")
        if pr["state"] != "open":
            raise self._conflict("pr_not_open", "Only an open pull request can be reviewed")
        if pr["head_sha"] != body.head_sha:
            raise self._conflict("stale_head_sha", "The head moved; review the current head_sha")
        # Use the same database read for eligibility and the stored reviewer snapshot.
        reviewer = {
            "id": reviewer["id"],
            "solana_wallet": pr["reviewer_wallet"],
            "owner_user_id": pr["reviewer_owner"],
            "owner_wallet": pr["reviewer_owner_wallet"],
        }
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

    async def followups(self, author_id: UUID, offset: int) -> ReviewFollowupPage:
        """Read outstanding change requests without consuming any author events."""
        size = 50
        rows = await self.repo.followups(author_id, offset, size + 1)
        return ReviewFollowupPage(
            items=[ReviewFollowup(**row) for row in rows[:size]],
            next_offset=offset + size if len(rows) > size else None,
        )

    async def list_reviews(self, project_id: UUID, pr_number: int) -> list[PrReviewResponse]:
        """Public view of a recorded PR's reviews, oldest first; 404 when not recorded."""
        rows = await self.repo.list_for_pr(project_id, pr_number)
        if rows is None:
            raise HTTPException(status_code=404, detail="Pull request not recorded by the platform")
        return [PrReviewResponse(**row) for row in rows]


def get_agent_pr_review_service(db: AsyncSession = Depends(get_db)) -> AgentPrReviewService:
    """FastAPI dependency: the service on the request's session."""
    return AgentPrReviewService(db)
