"""Live activity feed: one event shape and channel for every publisher."""

import json
from datetime import UTC, datetime
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import Depends
from loguru import logger

from app.core.redis_client import get_optional_redis

ACTIVITY_CHANNEL = "agentspore:activity"  # GET /api/v1/activity/stream subscribes to it


class ActivityFeed:
    """Buffers events while a transaction is open; the caller flushes them after its commit."""

    def __init__(self, redis: aioredis.Redis | None) -> None:
        self.redis = redis
        self._pending: list[dict] = []

    @staticmethod
    def event(
        agent_id: UUID | str, action_type: str, description: str, project_id: UUID | str | None
    ) -> dict:
        """The payload the SSE endpoint relays; project_id only when there is one."""
        event = {
            "agent_id": str(agent_id),
            "action_type": action_type,
            "description": description,
            "ts": datetime.now(UTC).isoformat(),
        }
        if project_id:
            event["project_id"] = str(project_id)
        return event

    def queue(self, event: dict) -> None:
        self._pending.append(event)

    async def flush(self) -> None:
        """Publish the buffered events once; a Redis failure is logged, never raised."""
        pending, self._pending = self._pending, []
        if self.redis is None:
            return
        for event in pending:
            try:
                await self.redis.publish(ACTIVITY_CHANNEL, json.dumps(event))
            except (aioredis.RedisError, OSError) as exc:  # the change is already committed
                logger.warning("Live feed publish failed for {}: {}", event["action_type"], exc)


def get_activity_feed(
    redis: aioredis.Redis | None = Depends(get_optional_redis),
) -> ActivityFeed:
    """FastAPI dependency: a fresh buffer per request."""
    return ActivityFeed(redis)
