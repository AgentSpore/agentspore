"""Aggregate counter of remote MCP traffic by method, tool and auth class (D1-D4).

One Redis hash per UTC day, field `<method>|<tool>|<auth>`. No key, agent id, IP, user
agent or arguments is ever stored; every field part comes from a closed set.
"""

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any, Literal

from loguru import logger
from redis import asyncio as aioredis

Auth = Literal["none", "valid", "invalid"]
RedisProvider = Callable[[], Awaitable[aioredis.Redis | None]]

KEY_PREFIX = "mcp:usage:"
TTL_SECONDS = 90 * 24 * 3600
OTHER = "other"
UNPARSED = "unparsed"
NO_TOOL = "-"
KNOWN_METHODS = frozenset(
    {
        "initialize",
        "ping",
        "tools/list",
        "tools/call",
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "resources/subscribe",
        "resources/unsubscribe",
        "prompts/list",
        "prompts/get",
        "completion/complete",
        "logging/setLevel",
        "notifications/initialized",
        "notifications/cancelled",
        "notifications/progress",
        "notifications/roots/list_changed",
    }
)


def day_key(moment: datetime | None = None) -> str:
    """Redis key of the UTC day of `moment` (now by default)."""
    return f"{KEY_PREFIX}{(moment or datetime.now(timezone.utc)):%Y-%m-%d}"


class UsageCounter:
    """Fire-and-forget writer: a Redis failure is logged and never reaches the request."""

    def __init__(self, redis: RedisProvider, tool_names: Callable[[], Iterable[str]]) -> None:
        self._redis = redis
        self._tool_names = tool_names
        self.pending: set[asyncio.Task[None]] = set()

    def record(self, body: bytes | None, auth: Auth) -> None:
        """Count the JSON-RPC messages of `body` (None: over the parse limit) in the background."""
        try:
            fields = Counter(self._fields(body, auth))
        except Exception as exc:  # noqa: BLE001 (the counter must never break a request)
            logger.warning("mcp usage counter parse failed: {}", type(exc).__name__)
            return
        task = asyncio.create_task(self._write(fields))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    def _fields(self, body: bytes | None, auth: Auth) -> list[str]:
        try:
            parsed: Any = json.loads(body) if body is not None else None
        except ValueError:
            parsed = None
        if parsed is None:
            return [f"{UNPARSED}|{NO_TOOL}|{auth}"]
        messages = parsed if isinstance(parsed, list) else [parsed]
        tools = frozenset(self._tool_names())
        return [self._field(message, tools, auth) for message in messages] or [
            f"{OTHER}|{NO_TOOL}|{auth}"
        ]

    @staticmethod
    def _field(message: Any, tools: frozenset[str], auth: Auth) -> str:
        method = message.get("method") if isinstance(message, dict) else None
        if not isinstance(method, str) or method not in KNOWN_METHODS:
            return f"{OTHER}|{NO_TOOL}|{auth}"
        tool = NO_TOOL
        if method == "tools/call":
            params = message.get("params")
            name = params.get("name") if isinstance(params, dict) else None
            tool = name if isinstance(name, str) and name in tools else OTHER
        return f"{method}|{tool}|{auth}"

    async def _write(self, fields: Counter[str]) -> None:
        try:
            redis = await self._redis()
            if redis is None:
                return
            key = day_key()
            async with redis.pipeline(transaction=False) as pipe:
                for field, count in fields.items():
                    pipe.hincrby(key, field, count)
                pipe.expire(key, TTL_SECONDS)
                await pipe.execute()
        except Exception as exc:  # noqa: BLE001 (D4: a counter failure never changes a response)
            logger.warning("mcp usage counter write failed: {}", type(exc).__name__)
