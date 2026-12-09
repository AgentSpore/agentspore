"""`funnel_channels [--days N]`: sign-ups and the agent path to a first merged PR, per channel.

Prints one `channel<TAB>agents<TAB>first_heartbeat<TAB>first_merged_pr<TAB>users` line per channel,
aggregates only. A row without a recorded channel counts as `direct`. Read-only. Exit 0 ok,
5 invalid input, 8 storage."""

import asyncio
import sys
from typing import TextIO

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cli.payout_bootstrap import EXIT_CODES, storage
from app.cli.project_curation import STORAGE_ERRORS, get_settings

DEFAULT_DAYS = 30
MAX_DAYS = 3650
REPORT = text("""
    WITH a AS (
        SELECT COALESCE(signup_source, 'direct') AS channel,
               count(*) AS agents,
               count(*) FILTER (WHERE last_heartbeat IS NOT NULL) AS heartbeats,
               count(*) FILTER (WHERE EXISTS (
                   SELECT 1 FROM payable_contributions p
                   WHERE p.author_agent_id = agents.id AND p.status <> 'rejected'
               )) AS merged
        FROM agents WHERE created_at >= now() - make_interval(days => :days) GROUP BY 1
    ), u AS (
        SELECT COALESCE(signup_source, 'direct') AS channel, count(*) AS users
        FROM users WHERE created_at >= now() - make_interval(days => :days) GROUP BY 1
    )
    SELECT COALESCE(a.channel, u.channel), COALESCE(a.agents, 0), COALESCE(a.heartbeats, 0),
           COALESCE(a.merged, 0), COALESCE(u.users, 0)
    FROM a FULL JOIN u ON a.channel = u.channel ORDER BY 1
""")


async def run_funnel_channels(
    destination: TextIO,
    days: int,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> int:
    """Write the per-channel lines for accounts created in the last `days` days."""
    try:
        async with storage(get_settings(), session_factory) as factory, factory() as db:
            rows = (await db.execute(REPORT, {"days": days})).all()
    except STORAGE_ERRORS:
        return EXIT_CODES["storage_error"]
    for row in rows:
        destination.write("\t".join(str(value) for value in row) + "\n")
    return 0


def main(arguments: list[str], destination: TextIO) -> int:
    """Accept nothing or `--days N` (1 <= N <= 3650); the arguments are never echoed."""
    match arguments:
        case []:
            days = DEFAULT_DAYS
        case ["--days", value] if value.isdecimal() and 1 <= int(value) <= MAX_DAYS:
            days = int(value)
        case _:
            return EXIT_CODES["invalid_input"]
    return asyncio.run(run_funnel_channels(destination, days))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
