"""Redis client — singleton, переиспользуется через FastAPI Depends."""

from __future__ import annotations

import redis.asyncio as aioredis
from loguru import logger
from redis.asyncio.client import PubSub
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app.core.config import get_settings
from app.core.logging import redact_secrets

_redis: aioredis.Redis | None = None

# A stalled Redis must fail a request in bounded time instead of hanging it.
REDIS_SOCKET_TIMEOUT_S = 5.0


class _Redis(aioredis.Redis):
    """Client whose pub/sub connections live in a pool without a read timeout.

    PubSub.listen() reads with the connection's socket_timeout as its timeout, so a request
    timeout on the shared pool would cut every idle SSE/WebSocket listener. Pub/sub therefore
    gets its own pool; the request pool keeps the bound.
    """

    def __init__(self, *, pubsub_pool: aioredis.ConnectionPool, **kwargs) -> None:
        super().__init__(**kwargs)
        self._pubsub_pool = pubsub_pool
        self._owns_pubsub_pool = True

    @classmethod
    def from_url(cls, url: str, *args, **kwargs):
        raise NotImplementedError("_Redis needs a separate pub/sub pool: use create_redis(url)")

    @classmethod
    def from_pool(cls, connection_pool: aioredis.ConnectionPool):
        raise NotImplementedError("_Redis needs a separate pub/sub pool: use create_redis(url)")

    def client(self) -> aioredis.Redis:
        # INVARIANT(redis-pubsub-pool): redis-py builds the derived client via self.__class__(...)
        # without pubsub_pool. Without this override that raises TypeError, and passing nothing
        # would silently give the derived client a timeout-bound pub/sub pool.
        derived = type(self)(
            connection_pool=self.connection_pool,
            single_connection_client=True,
            pubsub_pool=self._pubsub_pool,
        )
        derived._owns_pubsub_pool = (
            False  # the parent closes the shared pool, not the derived client
        )
        return derived

    def pubsub(self, **kwargs) -> PubSub:
        # redis-py annotates EventDispatcher but its Redis.pubsub passes the interface.
        return PubSub(
            self._pubsub_pool,
            event_dispatcher=self._event_dispatcher,  # ty: ignore[invalid-argument-type]
            **kwargs,
        )

    async def aclose(self, close_connection_pool: bool | None = None) -> None:
        await super().aclose(close_connection_pool)
        # Disconnect, keep the reference: pubsub() after aclose() reconnects on demand.
        if self._owns_pubsub_pool:
            await self._pubsub_pool.disconnect()


def create_redis(url: str) -> aioredis.Redis:
    """Build the shared client: bounded request commands, unbounded pub/sub reads."""
    common = {
        "decode_responses": True,
        "encoding": "utf-8",
        "socket_connect_timeout": REDIS_SOCKET_TIMEOUT_S,
    }
    request_pool = aioredis.ConnectionPool.from_url(
        url,
        socket_timeout=REDIS_SOCKET_TIMEOUT_S,
        retry=Retry(NoBackoff(), 0),
        **common,
    )
    client = _Redis(
        connection_pool=request_pool,
        pubsub_pool=aioredis.ConnectionPool.from_url(url, **common),
    )
    client.auto_close_connection_pool = True
    return client


async def init_redis() -> aioredis.Redis:
    """Инициализировать Redis-клиент при старте приложения."""
    global _redis
    settings = get_settings()
    _redis = create_redis(settings.redis_url)
    # Проверяем соединение
    await _redis.ping()
    # Log host/port/db, never the credential — redact_secrets() is a
    # defence-in-depth backstop, not a licence to log the raw URL here.
    logger.info("✅ Redis connected: {}", redact_secrets(settings.redis_url))
    return _redis


async def close_redis() -> None:
    """Закрыть Redis-клиент при остановке приложения."""
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None
        logger.info("👋 Redis connection closed")


async def get_redis() -> aioredis.Redis:
    """FastAPI dependency — возвращает готовый Redis-клиент."""
    if _redis is None:
        raise RuntimeError("Redis not initialized. Call init_redis() first.")
    return _redis


def get_optional_redis() -> aioredis.Redis | None:
    """FastAPI dependency for best-effort publishers: None when Redis was never initialized."""
    return _redis
