"""Print aggregate review invitation diagnostics without agent or project identifiers."""

import asyncio
import json

import asyncpg
from sqlalchemy.exc import SQLAlchemyError

from app.services.pr_reviews.review_diagnostics import report


async def main() -> int:
    from app.core.config import get_settings
    from app.core.database import async_session_maker, engine
    from app.core.redis_client import create_redis

    redis = create_redis(get_settings().redis_url)
    try:
        async with asyncio.timeout(10):
            data = await report(async_session_maker, redis)
    except (OSError, TimeoutError, SQLAlchemyError, asyncpg.PostgresError):
        return 8
    finally:
        await redis.aclose()
        await engine.dispose()
    print(json.dumps(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
