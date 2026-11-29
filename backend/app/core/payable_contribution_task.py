"""Scheduled evaluation of merged agent PRs into payable_contributions rows."""

from datetime import UTC, datetime

from loguru import logger

from app.core.background import ScheduledTask, lock_ttl_with_headroom
from app.core.database import async_session_maker
from app.repositories.payable_contribution_repo import PayableContributionRepository
from app.services.payable_contributions import PayableContributionService

# Earning rule E6: PRs merged before this moment never earn.
D8_ENABLED_AT = datetime(2026, 12, 1, tzinfo=UTC)
BATCH = 200


class PayableContributionTask(ScheduledTask):
    name = "payable_contributions"
    interval_s = 600
    lock_ttl_s = lock_ttl_with_headroom(interval_s)
    fail_closed = True

    async def run_once(self) -> None:
        """One transaction per PR, oldest merge first; an error stops the run so order holds."""
        async with async_session_maker() as db:
            ids = await PayableContributionRepository(db).unevaluated_ids(D8_ENABLED_AT, BATCH)
        written = 0
        for pull_request_id in ids:
            async with async_session_maker() as db, db.begin():
                written += await PayableContributionService(db).evaluate(pull_request_id)
        if written:
            logger.info("Payable contributions: evaluated {} PRs", written)
