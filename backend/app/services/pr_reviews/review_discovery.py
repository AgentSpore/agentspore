"""Limit anonymous GitHub reads across REST and MCP without caching reviewer eligibility."""

import asyncio
from uuid import UUID

import httpx
from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.services.pr_reviews.review_queue import ReviewQueue


class ReviewDiscovery(ReviewQueue):
    check_seconds = 9  # Keep the final database check inside the 12-second request cap.
    BUDGET = "review-queue:v1:refreshes"

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], client: httpx.AsyncClient, redis: Redis
    ):
        super().__init__(sessions, client, get_settings().github_org)
        self.redis = redis

    @classmethod
    async def discover(
        cls, sessions: async_sessionmaker[AsyncSession], redis: Redis | None, reviewer: UUID
    ) -> dict:
        if redis is None:
            raise HTTPException(503, "Review queue temporarily unavailable")
        try:
            async with asyncio.timeout(12), httpx.AsyncClient(timeout=3, trust_env=False) as client:
                return await cls(sessions, client, redis).list_for(reviewer)
        except (RedisError, OSError) as exc:
            raise HTTPException(503, "Review queue temporarily unavailable") from exc

    async def _status(self, repo: str, number: int, sha: str) -> str | None:
        key = f"review-queue:v1:{repo}:{number}:{sha}"
        # The in-flight marker outlives the entire request, including cancellation.
        if not await self.redis.set(key, "busy", ex=30, nx=True):
            cached = await self.redis.get(key)
            if cached == "skip":
                return None
            if cached in ("success", "failure", "pending", "unknown"):
                return cached
            raise ValueError("Check temporarily unavailable")

        # Each refresh makes at most two anonymous requests (PR metadata and CI).
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(self.BUDGET)
            pipe.expire(self.BUDGET, 3600, nx=True)
            count, _ = await pipe.execute()
        if count > 20:
            raise ValueError("Review queue refresh budget exhausted")
        status = await super()._status(repo, number, sha)
        await self.redis.set(key, status or "skip", ex=300)
        return status
