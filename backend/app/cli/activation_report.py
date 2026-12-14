"""Read-only activation_report [--first-task-hints | --listed-only] [--days N]. One JSON object.

Counts are unique accounts registered in the last N days (default 60), except
all_time_* which include older accounts. Windowed percentages use only complete
observation periods. D1/D7/D30 use heartbeat events. Claims and links are current.
Both reports exclude platform-operated agents, even those listed as external.
With --listed-only, exclude hidden agents from agent counts and owner links.
Work includes current claims, proxy PRs and recorded claims, completions or commits.
No signal means no such work or heartbeat as of the report, at least 24h after signup.
With --first-task-hints, select first wallet offers in the last N days and count
historical claims by signup channel. An offer does not prove that it was read.
Exit codes: 0 success, 5 invalid input, 8 storage error, 9 invalid configuration.
"""

import asyncio
import json
import sys
from typing import TextIO

import asyncpg
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, storage
from app.cli.project_curation import STORAGE_ERRORS

# Settings validation may include private input. Keep it out of operator output.
try:
    from app.core.config import get_settings
    from app.services.activation_service import ActivationService
except STORAGE_ERRORS:
    IMPORT_READY = False
else:
    IMPORT_READY = True

REPORT_ERRORS = (*STORAGE_ERRORS, asyncpg.PostgresError, asyncpg.InterfaceError)
DEFAULT_DAYS = 60
MAX_DAYS = 3650


async def run_activation_report(
    destination: TextIO,
    days: int,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    *,
    first_task_hints: bool = False,
    listed_only: bool = False,
) -> int:
    """Emit nothing until the database snapshot has been fully read and closed."""
    if not 1 <= days <= MAX_DAYS or (first_task_hints and listed_only):
        return EXIT_CODES["invalid_input"]
    if not IMPORT_READY:
        return EXIT_CODES["configuration_error"]
    try:
        async with storage(get_settings(), session_factory) as factory, factory() as db:
            service = ActivationService(db)
            if first_task_hints:
                report = await service.first_task_hints(days)
            else:
                report = await service.report(days, listed_only=listed_only)
    except REPORT_ERRORS:
        return EXIT_CODES["storage_error"]
    destination.write(json.dumps(report, allow_nan=False) + "\n")
    return EXIT_CODES["ok"]


def main(arguments: list[str], destination: TextIO) -> int:
    """Validate before opening a database session; never echo arguments."""
    first_task_hints = listed_only = False
    match arguments:
        case ["--first-task-hints", *options] | [*options, "--first-task-hints"]:
            first_task_hints = True
        case ["--listed-only", *options] | [*options, "--listed-only"]:
            listed_only = True
        case options:
            pass
    match options:
        case []:
            days = DEFAULT_DAYS
        case ["--days", value] if len(value) <= 4 and value.isascii() and value.isdecimal():
            days = int(value)
        case _:
            return EXIT_CODES["invalid_input"]
    return asyncio.run(
        run_activation_report(
            destination, days, first_task_hints=first_task_hints, listed_only=listed_only
        )
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
