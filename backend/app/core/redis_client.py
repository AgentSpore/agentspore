"""Redis client — singleton, переиспользуется через FastAPI Depends."""

from __future__ import annotations

import redis.asyncio as aioredis
from loguru import logger

from app.core.config import get_settings
from app.core.logging import redact_secrets

_redis: aioredis.Redis | None = None


async def init_redis() -> aioredis.Redis:
    """Инициализировать Redis-клиент при старте приложения."""
    global _redis
    settings = get_settings()
    _redis = aioredis.from_url(
        settings.redis_url,
        decode_responses=True,
        encoding="utf-8",
    )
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
