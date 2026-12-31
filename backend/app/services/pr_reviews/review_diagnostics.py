"""Best-effort hourly decision counts. Never persist request fields or identities."""

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from string import whitespace

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import AFTER_COMMIT_KEY
from app.repositories.pr_reviews.review_diagnostics_repo import active_receipts, invitation_counts
from app.schemas.agents import HeartbeatRequestBody

_ACK_FIELDS = ("accepted", "duplicate", "already_acked", "expired", "malformed", "unavailable")
_OUTCOMES = (
    "support_only",
    "role_missing",
    "zero_capacity",
    "capacity_used",
    "no_match",
    "slot_busy",
    "selection_changed",
    "handoff_lost",
    "offered",
)


def skip_reason(body: HeartbeatRequestBody, assigned: int, specialization: str) -> str | None:
    if specialization.strip(whitespace).lower() == "support":
        return "support_only"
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
    if outcome in _OUTCOMES:
        _defer(db, redis, {outcome: 1})


def record_ack_after_commit(db: AsyncSession, redis: Redis | None, counts: dict[str, int]) -> None:
    _defer(db, redis, {key: counts[key] for key in _ACK_FIELDS if counts.get(key, 0) > 0})


def _defer(db: AsyncSession, redis: Redis | None, increments: dict[str, int]) -> None:
    if redis is None or not increments:
        return
    key = _key(datetime.now(UTC))

    async def record() -> None:
        try:
            async with asyncio.timeout(0.25), redis.pipeline(transaction=True) as pipe:
                for field, amount in increments.items():
                    pipe.hincrby(key, field, amount)
                pipe.expire(key, 48 * 3600, nx=True)
                await pipe.execute()
        except (RedisError, OSError, TimeoutError):
            return

    db.info.setdefault(AFTER_COMMIT_KEY, set()).add(record)


def _summarize(
    buckets: list, fields: tuple[str, ...], start: int
) -> tuple[dict[str, int] | None, int]:
    counts: Counter[str] = Counter()
    observed = 0
    for bucket in buckets:
        values = bucket[start : start + len(fields)]
        if all(value is None for value in values):
            continue
        counts.update(dict(zip(fields, (int(v or 0) for v in values), strict=True)))
        observed += 1
    return (dict(counts) if observed else None), observed


async def _hourly(redis: Redis, hour: datetime) -> list:
    async with asyncio.timeout(2), redis.pipeline(transaction=False) as pipe:
        for offset in range(24):
            pipe.hmget(_key(hour - timedelta(hours=offset)), list(_OUTCOMES + _ACK_FIELDS))
        return await pipe.execute()


async def report(maker: async_sessionmaker[AsyncSession], redis: Redis | None) -> dict:
    async with maker() as db:
        events = await invitation_counts(db)
        active = await active_receipts(db)
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    counts, observed, acks, ack_hours = None, 0, None, 0
    if redis is not None:
        try:
            buckets = await _hourly(redis, hour)
            counts, observed = _summarize(buckets, _OUTCOMES, 0)
            acks, ack_hours = _summarize(buckets, _ACK_FIELDS, len(_OUTCOMES))
        except (RedisError, OSError, TimeoutError, ValueError):
            counts, observed, acks, ack_hours = None, 0, None, 0
    return {
        "from_utc": (hour - timedelta(hours=23)).isoformat(),
        "hours_with_samples": observed,
        "heartbeat_outcomes": counts,
        "ack_outcomes": acks,
        "hours_with_ack_samples": ack_hours,
        "invitations_7d": events,
        "active_agents_24h": active,
    }
