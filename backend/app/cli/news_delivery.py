"""`news_delivery`: print `news_id<TAB>distinct agents` for every item in news.json. Read-only.
Exit 0 ok, 5 invalid input, 8 storage."""

import asyncio
import sys
from typing import Any, TextIO

from redis.exceptions import RedisError

from app.cli.payout_bootstrap import EXIT_CODES
from app.core.config import get_settings
from app.core.redis_client import create_redis
from app.services.platform_news import get_platform_news
from app.services.platform_news_delivery import delivery_key

STORAGE_ERRORS = (RedisError, OSError, RuntimeError, ValueError)


async def run_report(destination: TextIO, redis: Any) -> int:
    """Write one line per news id, newest first; 8 when Redis fails."""
    try:
        for item in get_platform_news().items:
            destination.write(f"{item.id}\t{await redis.pfcount(delivery_key(item.id))}\n")
    except STORAGE_ERRORS:
        return EXIT_CODES["storage_error"]
    return 0


async def _with_redis(destination: TextIO) -> int:
    try:
        redis = create_redis(get_settings().redis_url)
    except STORAGE_ERRORS:
        return EXIT_CODES["storage_error"]
    try:
        return await run_report(destination, redis)
    finally:
        await redis.aclose()


def main(arguments: list[str], destination: TextIO) -> int:
    """Takes no arguments; they are never echoed."""
    if arguments:
        return EXIT_CODES["invalid_input"]
    return asyncio.run(_with_redis(destination))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdout))
