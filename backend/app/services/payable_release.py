"""Release of held payable contributions after hold_until: payable unless the merge was reverted."""

from uuid import UUID

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.services.github_merge_checks import GitHubMergeChecks, GitHubUnavailableError
from app.services.payable_contributions import BATCH


class PayableReleaseService:
    """Settles one due held row in the caller's transaction."""

    def __init__(self, db: AsyncSession, checks: GitHubMergeChecks) -> None:
        self.repo = PayableContributionRepository(db)
        self.checks = checks

    async def release(self, row_id: UUID) -> str | None:
        """New status of the row; None when it stays held (taken elsewhere, GitHub unsure)."""
        row = await self.repo.lock_due_held(row_id)
        if row is None:
            return None
        verdict = await self._verdict(row)
        if verdict is None:
            return None
        status, reason = verdict
        await self.repo.settle(row_id, status, [reason] if reason else [])
        return status

    async def _verdict(self, row: dict) -> tuple[str, str | None] | None:
        """(status, added reason), or None to keep holding. Anything unproven fails closed."""
        if row["pull_request_id"] is None:
            return "rejected", "pr_deleted"
        if not row["merge_commit_sha"]:
            return "rejected", "no_merge_commit"
        try:
            reverted = await self.checks.is_reverted(
                row["title"], row["merge_commit_sha"], row["pr_number"], row["merged_at"]
            )
        except GitHubUnavailableError as exc:
            logger.warning("Payable release: GitHub unavailable for row {}: {}", row["id"], exc)
            return None
        if reverted is None:
            logger.warning("Payable release: revert check hit the page cap for row {}", row["id"])
            return None
        return ("rejected", "reverted") if reverted else ("payable", None)


async def release_held(maker: async_sessionmaker[AsyncSession], checks: GitHubMergeChecks) -> int:
    """Settle held rows past hold_until, oldest first, one transaction per row.

    A row failing in the database is logged and skipped: rows do not depend on each other's order here.
    """
    async with maker() as db:
        ids = await PayableContributionRepository(db).due_held_ids(BATCH)
    settled = 0
    for row_id in ids:
        try:
            async with maker() as db, db.begin():
                settled += await PayableReleaseService(db, checks).release(row_id) is not None
        except SQLAlchemyError:
            logger.exception("payable release failed for row {}", row_id)
    if settled:
        logger.info("Payable contributions: settled {} held rows", settled)
    return settled
