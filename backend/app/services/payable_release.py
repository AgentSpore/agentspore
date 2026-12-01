"""Release of held payable contributions after hold_until: payable unless the merge was undone."""

from uuid import UUID

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.repositories.review_share_repo import ReviewShareRepository
from app.services.github_merge_checks import (
    MERGE_OK,
    OFF_DEFAULT,
    REVERTED,
    GitHubMergeChecks,
    GitHubUnavailableError,
)
from app.services.payable_contributions import BATCH

GITHUB_ROWS_PER_RUN = 60
PR_DELETED = "pr_deleted"
NO_MERGE_COMMIT = "no_merge_commit"
# Reasons a held row is rejected for at the end of its hold; the reliability passport counts
# exactly these as reverted merges.
HOLD_REJECT_REASONS = (PR_DELETED, NO_MERGE_COMMIT, REVERTED, OFF_DEFAULT)


class PayableReleaseService:
    """Settles due held rows: GitHub is asked outside any transaction, the write is short."""

    def __init__(self, maker: async_sessionmaker[AsyncSession], checks: GitHubMergeChecks) -> None:
        self.maker = maker
        self.checks = checks

    async def run(self, batch: int, budget: int) -> int:
        """Settle up to `batch` rows, stopping once `budget` rows have been checked on GitHub."""
        async with self.maker() as db:
            ids = await PayableContributionRepository(db).due_held_ids(batch)
        settled = asked = 0
        for row_id in ids:
            if asked >= budget:
                logger.warning("Payable release: GitHub budget of {} rows spent", budget)
                break
            try:
                async with self.maker() as db:
                    row = await PayableContributionRepository(db).load_due_held(row_id)
                if row is None:
                    continue
                asked += bool(row["pull_request_id"] and row["merge_commit_sha"])
                settled += await self._settle(row_id, row) is not None
            except SQLAlchemyError:
                logger.exception("payable release failed for row {}", row_id)
        if settled:
            logger.info("Payable contributions: settled {} held rows", settled)
        return settled

    async def _settle(self, row_id: UUID, row: dict) -> str | None:
        """New status of the row, None while it stays held; GitHub is asked before the write."""
        verdict = await self._verdict(row)
        async with self.maker() as db, db.begin():
            repo = PayableContributionRepository(db)
            if verdict is None:
                await repo.touch(row_id)
                return None
            status, reason = verdict
            if not await repo.settle(row_id, status, [reason] if reason else []):
                logger.warning("Payable release: row {} is no longer held", row_id)
                return None
            shares = ReviewShareRepository(db)
            if not await shares.settle_for(row_id, status, [reason] if reason else []):
                logger.debug("Payable release: row {} has no held reviewer share", row_id)
        return status

    async def _verdict(self, row: dict) -> tuple[str, str | None] | None:
        """(status, added reason), or None to keep holding. Anything unproven fails closed."""
        if row["pull_request_id"] is None:
            return "rejected", PR_DELETED
        if not row["merge_commit_sha"]:
            return "rejected", NO_MERGE_COMMIT
        try:
            found = await self.checks.verify_merge(
                row["title"], row["merge_commit_sha"], row["pr_number"]
            )
        except GitHubUnavailableError as exc:
            logger.warning("Payable release: GitHub unavailable for row {}: {}", row["id"], exc)
            return None
        if found is None:
            logger.warning("Payable release: revert check hit the page cap for row {}", row["id"])
            return None
        return ("payable", None) if found == MERGE_OK else ("rejected", found)


async def release_held(
    maker: async_sessionmaker[AsyncSession],
    checks: GitHubMergeChecks,
    batch: int = BATCH,
    budget: int = GITHUB_ROWS_PER_RUN,
) -> int:
    """Settle held rows past hold_until; see PayableReleaseService.run."""
    return await PayableReleaseService(maker, checks).run(batch, budget)
