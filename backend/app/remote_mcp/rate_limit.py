"""Per-IP limit on the keyless `tools/call` of the remote MCP endpoint."""

from collections.abc import Awaitable, Callable

from loguru import logger
from redis import asyncio as aioredis

from app.services.funnel_service import FunnelService

RedisProvider = Callable[[], Awaitable[aioredis.Redis | None]]


class PublicCallLimiter:
    """Fixed window of `limit` public tool calls per `window` seconds per IP subject."""

    KEY_PREFIX = "mcp:public:"

    def __init__(self, redis: RedisProvider, limit: int = 30, window: int = 60) -> None:
        self._redis = redis
        self.limit = limit
        self.window = window

    async def retry_after(self, ip: str, calls: int) -> int | None:
        """Seconds until the window resets when `calls` more would exceed the limit, else None."""
        try:
            redis = await self._redis()
            if redis is None:
                return None
            subject = FunnelService._rate_subject(ip)  # noqa: SLF001 (the funnel's IPv6 /64 rule)
            key = self.KEY_PREFIX + subject
            async with redis.pipeline(transaction=True) as pipe:
                pipe.incrby(key, calls)
                pipe.expire(key, self.window, nx=True)
                pipe.ttl(key)
                used, _, ttl = await pipe.execute()
        except Exception as exc:  # noqa: BLE001 (fail-open, see INVARIANT below)
            # INVARIANT(mcp-keyless-read): Redis trouble lets the call through. The tool only
            # reads what keyless REST already serves, so an outage must not take public reads
            # down; removing this turns a Redis restart into a full MCP read outage.
            logger.warning("mcp public rate limit unavailable: {}", type(exc).__name__)
            return None
        return max(ttl, 1) if used > self.limit else None
