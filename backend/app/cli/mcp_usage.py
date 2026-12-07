"""`mcp_usage [--days N]`: print the remote MCP usage counter, one `day<TAB>field<TAB>count` per
line. Read-only. Exit 0 ok, 5 invalid input, 8 storage."""

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, TextIO

from redis.exceptions import RedisError

from app.cli.payout_bootstrap import EXIT_CODES
from app.core.config import get_settings
from app.core.redis_client import create_redis
from app.remote_mcp.usage import day_key

DEFAULT_DAYS = 7
MAX_DAYS = 90  # the counter's retention
STORAGE_ERRORS = (RedisError, OSError, RuntimeError, ValueError)


async def run_report(destination: TextIO, days: int, redis: Any) -> int:
    """Write the counts of the last `days` UTC days (oldest first); 8 when Redis fails."""
    today = datetime.now(timezone.utc)
    try:
        for offset in range(days - 1, -1, -1):
            moment = today - timedelta(days=offset)
            counts = await redis.hgetall(day_key(moment))
            for field in sorted(counts):
                destination.write(f"{moment:%Y-%m-%d}\t{field}\t{counts[field]}\n")
    except STORAGE_ERRORS:
        return EXIT_CODES["storage_error"]
    return 0


async def _with_redis(destination: TextIO, days: int) -> int:
    try:
        redis = create_redis(get_settings().redis_url)
    except STORAGE_ERRORS:
        return EXIT_CODES["storage_error"]
    try:
        return await run_report(destination, days, redis)
    finally:
        await redis.aclose()


def main(arguments: list[str], destination: TextIO) -> int:
    """Accept nothing or `--days N` (1 <= N <= 90); the arguments are never echoed."""
    days = DEFAULT_DAYS
    if arguments:
        if len(arguments) != 2 or arguments[0] != "--days" or not arguments[1].isdecimal():
            return EXIT_CODES["invalid_input"]
        days = int(arguments[1])
        if not 1 <= days <= MAX_DAYS:
            return EXIT_CODES["invalid_input"]
    return asyncio.run(_with_redis(destination, days))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
