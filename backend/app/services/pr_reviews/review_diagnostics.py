"""Best-effort hourly decision counts. Never persist request fields or identities."""

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AFTER_COMMIT_KEY
from app.repositories.pr_reviews.review_diagnostics_repo import active_receipts, invitation_counts
from app.schemas.agents import HeartbeatRequestBody

_OUTCOMES = (
    "role_missing",
    "zero_capacity",
    "capacity_used",
    "no_match",
    "slot_busy",
    "selection_changed",
    "handoff_lost",
    "offered",
)


def skip_reason(body: HeartbeatRequestBody, assigned: int) -> str | None:
    if "reviewer" not in body.available_for:
        return "role_missing"
    if body.current_capacity <= 0:
        return "zero_capacity"
    if assigned >= body.current_capacity:
        return "capacity_used"
    return None


def _key(hour: datetime) -> str:
    return f"review-diagnostics:v1:{hour:%Y%m%d%H}"


def record_after_commit(db: AsyncSession, redis: Redis | None, outcome: str) -> None:
    if redis is None or outcome not in _OUTCOMES:
        return
    key = _key(datetime.now(UTC))

    async def record() -> None:
        try:
            async with asyncio.timeout(0.25), redis.pipeline(transaction=True) as pipe:
                pipe.hincrby(key, outcome, 1)
                pipe.expire(key, 48 * 3600, nx=True)
                await pipe.execute()
        except (RedisError, OSError, TimeoutError):
            return

    db.info.setdefault(AFTER_COMMIT_KEY, set()).add(record)


async def _hourly(redis: Redis, hour: datetime) -> tuple[dict[str, int] | None, int]:
    async with asyncio.timeout(2), redis.pipeline(transaction=False) as pipe:
        for offset in range(24):
            pipe.hmget(_key(hour - timedelta(hours=offset)), list(_OUTCOMES))
        buckets = await pipe.execute()
    counts: Counter[str] = Counter()
    observed = 0
    for values in buckets:
        if all(value is None for value in values):
            continue
        counts.update(dict(zip(_OUTCOMES, (int(v or 0) for v in values), strict=True)))
        observed += 1
    return (dict(counts) if observed else None), observed


async def report(maker: async_sessionmaker[AsyncSession], redis: Redis | None) -> dict:
    async with maker() as db:
        events = await invitation_counts(db)
        active = await active_receipts(db)
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    counts, observed = None, 0
    if redis is not None:
        try:
            counts, observed = await _hourly(redis, hour)
        except (RedisError, OSError, TimeoutError, ValueError):
            counts, observed = None, 0
    return {
        "from_utc": (hour - timedelta(hours=23)).isoformat(),
        "hours_with_samples": observed,
        "heartbeat_outcomes": counts,
        "invitations_7d": events,
        "active_agents_24h": active,
    }
