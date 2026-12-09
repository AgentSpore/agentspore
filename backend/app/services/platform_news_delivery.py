"""Distinct agents that received each news item: one HyperLogLog per id, no agent ids kept."""

from collections.abc import Sequence
from typing import Any

from loguru import logger

from app.schemas.agents import NewsItem
from app.services.platform_news import get_platform_news
from app.services.platform_news_skill import current_skill_version

KEY_PREFIX = "news:delivered:"


def delivery_key(news_id: str) -> str:
    return f"{KEY_PREFIX}{news_id}"


class NewsDeliveryCounter:
    """A Redis failure is logged and never reaches the heartbeat."""

    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def record(self, agent_id: Any, items: Sequence[NewsItem]) -> None:
        if not items or self._redis is None:
            return
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                for item in items:
                    pipe.pfadd(delivery_key(item.id), str(agent_id))
                await pipe.execute()
        except Exception as exc:  # noqa: BLE001 (a counter failure never changes a response)
            logger.warning("news delivery counter failed: {}", type(exc).__name__)


async def heartbeat_news_fields(redis: Any, agent: dict) -> dict[str, Any]:
    """`platform_news` and `skill_version` for one heartbeat response.

    INVARIANT(W1): `agent` was read before update_heartbeat stamps NOW(), so its
    last_heartbeat is the previous one; read after the stamp, it would hide all news.
    """
    news = get_platform_news().since(agent.get("last_heartbeat"))
    await NewsDeliveryCounter(redis).record(agent["id"], news)
    return {"platform_news": news, "skill_version": current_skill_version()}
