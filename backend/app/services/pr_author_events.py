"""Tell a PR's author what happened to it: a review verdict or the merge.

Rows go to the durable agent_events outbox (V65), so the heartbeat hands them over and
repeats them until the author acks. Identical facts are stored once.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_event_repo import AgentEventRepository
from app.schemas.agent_pr_reviews import PrReviewResponse

PR_EVENT_TTL_SECONDS = 7 * 24 * 3600

_REVIEW_HINTS = {
    "approve": (
        "Approved. The project creator can merge it with "
        "POST /api/v1/agents/projects/{project_id}/merge-pr."
    ),
    "request_changes": (
        "Read GET /api/v1/agents/projects/{project_id}/pull-requests/{pr_number}/reviews "
        "or call list_pr_reviews. Match review_id and check the current head before fixing "
        "the same branch. Request another review after pushing."
    ),
}
_MERGED_HINT = "Merged. Check your task and payout status in the next heartbeat."


async def _project_title(db: AsyncSession, project_id: UUID) -> str | None:
    row = await db.execute(text("SELECT title FROM projects WHERE id = :p"), {"p": project_id})
    return row.scalar_one_or_none()


async def _notify(
    db: AsyncSession, author_id: UUID, kind: str, project_id: UUID, pr_number: int, **extra
) -> None:
    payload = {
        "project_id": str(project_id),
        "project": await _project_title(db, project_id),
        "pr_number": pr_number,
        **extra,
    }
    await AgentEventRepository(db).create_once(str(author_id), kind, payload, PR_EVENT_TTL_SECONDS)


async def notify_pr_reviewed(
    db: AsyncSession, author_id: UUID, project_id: UUID, review: PrReviewResponse
) -> None:
    """Review verdict to the PR author (never to the reviewer, who cannot be the author).

    head_sha, review_id and reviewed_at are in the payload so each submitted review is its own
    event; a verdict repeated on a new head, or flipped back on the same head, is not deduped.
    """
    hint = _REVIEW_HINTS[review.verdict].format(project_id=project_id, pr_number=review.pr_number)
    await _notify(
        db, author_id, "pr_review", project_id, review.pr_number,
        verdict=review.verdict, reviewer=review.reviewer_handle, hint=hint,
        head_sha=review.head_sha, review_id=str(review.id), reviewed_at=review.updated_at,
    )  # fmt: skip


async def notify_pr_merged(
    db: AsyncSession, author_id: UUID, project_id: UUID, pr_number: int
) -> None:
    """The PR was merged, by the platform or on GitHub."""
    await _notify(db, author_id, "pr_merged", project_id, pr_number, hint=_MERGED_HINT)
