"""Sliding-window-log rate limiter on one Redis sorted set per (bucket, key)."""

import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.shared.limits.policy import Bucket, Limit
from app.shared.ports import Clock, RateLimitDecision

log = structlog.get_logger(__name__)

_SCRIPT = """
-- KEYS[1] zset; ARGV: now_ms, window_ms, limit, member
local now, window, limit = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
local allowed = 0
if count < limit then
  redis.call('ZADD', KEYS[1], now, ARGV[4]); count = count + 1; allowed = 1
end
redis.call('PEXPIRE', KEYS[1], window)
local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
local oldest_ms = now
if oldest[2] then oldest_ms = tonumber(oldest[2]) end
return {allowed, count, oldest_ms}
"""


class RedisRateLimiter:
    def __init__(self, redis: Redis, limits: Mapping[Bucket, Limit], clock: Clock) -> None:
        self._redis = redis
        self._limits = limits
        self._clock = clock
        self._script = redis.register_script(_SCRIPT)

    async def hit(self, bucket: str, key: str) -> RateLimitDecision:
        limit = self._limits[Bucket(bucket)]  # an unknown bucket is a programming error
        now = self._clock.now()
        now_ms = int(now.timestamp() * 1000)
        window_ms = limit.window_s * 1000
        member = f"{now_ms}:{uuid4().hex}"
        try:
            raw = await self._script(
                keys=[f"rl:{bucket}:{key}"], args=[now_ms, window_ms, limit.count, member]
            )
        except RedisError:
            log.error("rate_limiter_unavailable", bucket=bucket, exc_info=True)
            return RateLimitDecision(
                allowed=True,
                limit=limit.count,
                remaining=limit.count,
                reset_at=now + timedelta(seconds=limit.window_s),
                retry_after_s=0,
                degraded=True,
            )
        allowed, count, oldest_ms = int(raw[0]), int(raw[1]), int(raw[2])
        reset_ms = oldest_ms + window_ms
        return RateLimitDecision(
            allowed=bool(allowed),
            limit=limit.count,
            remaining=max(0, limit.count - count),
            reset_at=datetime.fromtimestamp(reset_ms / 1000, UTC),
            retry_after_s=0 if allowed else max(1, math.ceil((reset_ms - now_ms) / 1000)),
        )
