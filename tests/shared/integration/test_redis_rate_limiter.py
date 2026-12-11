import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import structlog
from redis.asyncio import Redis

from app.shared.limits.policy import Bucket, Limit
from app.shared.limits.redis_limiter import RedisRateLimiter
from tests.fakes import FakeClock

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)


def _limits(count: int = 3, window_s: int = 60) -> dict[Bucket, Limit]:
    return {bucket: Limit(count, window_s) for bucket in Bucket}


@pytest.fixture
async def redis(redis_url: str) -> Redis:  # type: ignore[misc]
    client = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    yield client  # type: ignore[misc]
    await client.aclose()


def _key() -> str:
    return uuid.uuid4().hex


async def test_counts_down_then_denies_with_retry_after(redis: Redis) -> None:
    clock = FakeClock(T0)
    limiter = RedisRateLimiter(redis, _limits(3, 60), clock)
    key = _key()
    decisions = [await limiter.hit("uploads", key) for _ in range(4)]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.remaining for d in decisions] == [2, 1, 0, 0]
    assert all(d.limit == 3 for d in decisions)
    assert decisions[0].retry_after_s == 0
    assert decisions[3].retry_after_s == 60
    assert decisions[3].reset_at == T0 + timedelta(seconds=60)
    assert not any(d.degraded for d in decisions)


async def test_window_boundary_is_inclusive(redis: Redis) -> None:
    clock = FakeClock(T0)
    limiter = RedisRateLimiter(redis, _limits(3, 60), clock)
    key = _key()
    for _ in range(3):
        await limiter.hit("uploads", key)
    clock.set(T0 + timedelta(seconds=59.999))
    denied = await limiter.hit("uploads", key)
    assert (denied.allowed, denied.retry_after_s) == (False, 1)
    clock.set(T0 + timedelta(seconds=60))
    assert (await limiter.hit("uploads", key)).allowed


async def test_sliding_window_frees_one_slot_at_a_time(redis: Redis) -> None:
    clock = FakeClock(T0)
    limiter = RedisRateLimiter(redis, _limits(3, 60), clock)
    key = _key()
    for offset in (0, 30, 40):
        clock.set(T0 + timedelta(seconds=offset))
        assert (await limiter.hit("uploads", key)).allowed
    clock.set(T0 + timedelta(seconds=60))
    assert (await limiter.hit("uploads", key)).allowed  # the hit at t0 left the window
    clock.set(T0 + timedelta(seconds=61))
    denied = await limiter.hit("uploads", key)
    assert denied.allowed is False
    assert denied.retry_after_s == 29  # the hit at t+30 leaves at t+90


async def test_denied_hits_do_not_extend_the_block(redis: Redis) -> None:
    clock = FakeClock(T0)
    limiter = RedisRateLimiter(redis, _limits(3, 60), clock)
    key = _key()
    for _ in range(3):
        await limiter.hit("uploads", key)
    for _ in range(100):
        assert not (await limiter.hit("uploads", key)).allowed
    clock.set(T0 + timedelta(seconds=60))
    assert (await limiter.hit("uploads", key)).allowed


async def test_buckets_and_keys_are_independent(redis: Redis) -> None:
    limiter = RedisRateLimiter(redis, _limits(1, 60), FakeClock(T0))
    key, other = _key(), _key()
    assert (await limiter.hit("uploads", key)).allowed
    assert not (await limiter.hit("uploads", key)).allowed
    assert (await limiter.hit("reads", key)).allowed
    assert (await limiter.hit("uploads", other)).allowed


async def test_key_ttl_is_at_most_the_window(redis: Redis) -> None:
    limiter = RedisRateLimiter(redis, _limits(3, 60), FakeClock(datetime.now(UTC)))
    key = _key()
    await limiter.hit("uploads", key)
    pttl = await redis.pttl(f"rl:uploads:{key}")
    assert 0 < pttl <= 60_000


async def test_fifty_concurrent_hits_allow_exactly_the_limit(redis: Redis) -> None:
    limiter = RedisRateLimiter(redis, _limits(5, 60), FakeClock(T0))
    key = _key()
    decisions = await asyncio.gather(*(limiter.hit("uploads", key) for _ in range(50)))
    assert sum(d.allowed for d in decisions) == 5


async def test_redis_down_fails_open_and_logs() -> None:
    dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2, socket_timeout=0.2)
    limiter = RedisRateLimiter(dead, _limits(3, 60), FakeClock(T0))
    try:
        with structlog.testing.capture_logs() as logs:
            decision = await limiter.hit("uploads", "k")
    finally:
        await dead.aclose()
    assert decision.allowed and decision.degraded
    assert (decision.limit, decision.remaining, decision.retry_after_s) == (3, 3, 0)
    assert decision.reset_at == T0 + timedelta(seconds=60)
    assert [e["event"] for e in logs] == ["rate_limiter_unavailable"]
