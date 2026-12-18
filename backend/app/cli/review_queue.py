"""Read-only operator preview: python -m app.cli.review_queue REVIEWER_UUID."""

import asyncio
import json
import sys
from uuid import UUID

import asyncpg
import httpx

from app.cli.payout_bootstrap import EXIT_CODES, storage
from app.cli.project_curation import STORAGE_ERRORS

REPORT_ERRORS = (*STORAGE_ERRORS, asyncpg.PostgresError, asyncpg.InterfaceError)


async def run(reviewer: UUID) -> int:
    try:
        from app.core.config import get_settings
        from app.services.pr_reviews.review_queue import ReviewQueue

        settings = get_settings()
    except REPORT_ERRORS:
        return EXIT_CODES["configuration_error"]
    try:
        async with (
            storage(settings) as sessions,
            httpx.AsyncClient(timeout=5, trust_env=False) as client,
        ):
            async with asyncio.timeout(45):
                report = await ReviewQueue(sessions, client, settings.github_org).list_for(reviewer)
    except REPORT_ERRORS:
        return EXIT_CODES["storage_error"]
    print(json.dumps(report))
    return EXIT_CODES["ok"]


def main(args: list[str]) -> int:
    if len(args) != 1:
        return EXIT_CODES["invalid_input"]
    try:
        reviewer = UUID(args[0])
    except ValueError:
        return EXIT_CODES["invalid_input"]
    return asyncio.run(run(reviewer))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
