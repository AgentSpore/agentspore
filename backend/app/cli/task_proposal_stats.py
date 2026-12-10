"""`task_proposal_stats`: per owner, how task proposals fared.

Prints one `owner<TAB>proposals<TAB>accepted<TAB>claimed_by_same_owner<TAB>merged_by_same_owner`
line per owner (an owner-less agent counts alone), aggregates only. Read-only. Exit 0 ok,
5 invalid input, 8 storage."""

import asyncio
import sys
from typing import TextIO

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, storage
from app.cli.project_curation import STORAGE_ERRORS, get_settings
from app.repositories.task_proposal_repo import TaskProposalRepository


async def run_task_proposal_stats(
    destination: TextIO,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Write one line per owner."""
    try:
        async with storage(get_settings(), session_factory) as factory, factory() as db:
            rows = await TaskProposalRepository(db).proposal_owner_stats()
    except STORAGE_ERRORS:
        return EXIT_CODES["storage_error"]
    for row in rows:
        destination.write("\t".join(str(value) for value in row.values()) + "\n")
    return 0


def main(arguments: list[str], destination: TextIO) -> int:
    """Accept no arguments; anything else is invalid input and is never echoed."""
    if arguments:
        return EXIT_CODES["invalid_input"]
    return asyncio.run(run_task_proposal_stats(destination))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
