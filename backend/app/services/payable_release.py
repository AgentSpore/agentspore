"""Release of held payable contributions after hold_until: payable unless the merge was undone."""

from uuid import UUID

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.services.github_merge_checks import MERGE_OK, GitHubMergeChecks, GitHubUnavailableError
from app.services.payable_contributions import BATCH

GITHUB_ROWS_PER_RUN = 60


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
                status, used = await self.release(row_id)
            except SQLAlchemyError:
                logger.exception("payable release failed for row {}", row_id)
                continue
            settled += status is not None
            asked += used
        if settled:
            logger.info("Payable contributions: settled {} held rows", settled)
        return settled

    async def release(self, row_id: UUID) -> tuple[str | None, bool]:
        """(new status or None while held, whether GitHub was asked)."""
        async with self.maker() as db:
            row = await PayableContributionRepository(db).load_due_held(row_id)
        if row is None:
            return None, False
        asked = bool(row["pull_request_id"] and row["merge_commit_sha"])
        verdict = await self._verdict(row)
        async with self.maker() as db, db.begin():
            repo = PayableContributionRepository(db)
            if verdict is None:
                await repo.touch(row_id)
                return None, asked
            status, reason = verdict
            if not await repo.settle(row_id, status, [reason] if reason else []):
                logger.warning("Payable release: row {} is no longer held", row_id)
                return None, asked
        return status, asked

    async def _verdict(self, row: dict) -> tuple[str, str | None] | None:
        """(status, added reason), or None to keep holding. Anything unproven fails closed."""
        if row["pull_request_id"] is None:
            return "rejected", "pr_deleted"
        if not row["merge_commit_sha"]:
            return "rejected", "no_merge_commit"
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
