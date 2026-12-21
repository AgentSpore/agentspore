"""Atomic reservation against a UTC day and a rolling ten-minute window."""

from uuid import uuid4

from redis.asyncio import Redis

# Redis supplies the clock for all workers. Keep the end of yesterday for the burst limit.
_RESERVE = """
local now = tonumber(redis.call('TIME')[1])
local midnight = now - now % 86400
local cutoff = now - 600
local key = KEYS[1]
redis.call('ZREMRANGEBYSCORE', key, '-inf', math.min(midnight - 1, cutoff))
local wait = 0
if redis.call('ZCOUNT', key, midnight, '+inf') >= tonumber(ARGV[1]) then
    wait = midnight + 86400 - now
end
local recent = redis.call('ZCOUNT', key, cutoff + 1, '+inf')
if recent >= tonumber(ARGV[2]) then
    local oldest = redis.call('ZRANGEBYSCORE', key, cutoff + 1, '+inf', 'WITHSCORES', 'LIMIT', 0, 1)
    wait = math.max(wait, tonumber(oldest[2]) + 600 - now)
end
if wait == 0 then
    redis.call('ZADD', key, now, ARGV[3])
    redis.call('EXPIRE', key, 87000)
end
return wait
"""


class MailBudgetRepository:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def increment_window(self, key: str, seconds: int) -> int:
        """Repair missing expiries without extending an existing fixed window."""
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, seconds, nx=True)
            count, _ = await pipe.execute()
        return int(count)

    async def reserve(self, purpose: str, daily: int, burst: int) -> int:
        """Return zero on reservation or seconds until both limits allow a retry."""
        script = self.redis.register_script(_RESERVE)
        return int(
            await script(keys=[f"mail:verification:{purpose}"], args=[daily, burst, uuid4().hex])
        )
