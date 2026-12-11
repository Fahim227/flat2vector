import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from redis.asyncio import Redis

from app.features.sketch_jobs.adapters.redis_budget import RedisAiBudget
from app.features.sketch_jobs.domain import AiBudgetExhausted, AiBudgetUnavailable, BudgetReservation
from tests.fakes import FakeClock

pytestmark = pytest.mark.integration

NOON = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 11)


@pytest.fixture
async def redis(redis_url: str) -> Redis:  # type: ignore[misc]
    client = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    await client.flushdb()
    yield client  # type: ignore[misc]
    await client.aclose()


def _budget(redis: Redis, cap_usd: float, clock: FakeClock | None = None) -> RedisAiBudget:
    return RedisAiBudget(redis, cap_usd=cap_usd, cost_per_image_usd=0.039, clock=clock or FakeClock(NOON))


def _id() -> str:
    return "job_" + uuid.uuid4().hex[:22]


async def test_reserve_until_the_cap_then_exhausted_with_retry_after(redis: Redis) -> None:
    budget = _budget(redis, 0.117)
    first = await budget.reserve(_id(), 3)
    assert (first.images, first.unit_cost_micros, first.day) == (3, 39000, TODAY)
    with pytest.raises(AiBudgetExhausted) as exc:
        await budget.reserve(_id(), 1)
    assert exc.value.retry_after_s == 12 * 3600


async def test_settle_releases_the_unused_part(redis: Redis) -> None:
    budget = _budget(redis, 0.117)
    r = await budget.reserve(_id(), 3)
    await budget.settle(r, images=1, calls=2)
    usage = await budget.usage(TODAY)
    assert usage is not None
    assert (usage.spent_micros, usage.reserved_micros, usage.calls, usage.images) == (39000, 0, 2, 1)
    await budget.reserve(_id(), 2)  # 39000 spent + 78000 held == cap
    with pytest.raises(AiBudgetExhausted):
        await budget.reserve(_id(), 1)


async def test_settle_twice_counts_once(redis: Redis) -> None:
    budget = _budget(redis, 1.0)
    r = await budget.reserve(_id(), 3)
    await budget.settle(r, images=3, calls=3)
    await budget.settle(r, images=3, calls=3)
    usage = await budget.usage(TODAY)
    assert usage is not None
    assert (usage.spent_micros, usage.reserved_micros, usage.calls, usage.images) == (117000, 0, 3, 3)


async def test_settle_clamps_images_to_the_reservation(redis: Redis) -> None:
    budget = _budget(redis, 1.0)
    r = await budget.reserve(_id(), 2)
    await budget.settle(r, images=9, calls=9)
    usage = await budget.usage(TODAY)
    assert usage is not None
    assert (usage.spent_micros, usage.images, usage.calls) == (78000, 2, 9)


async def test_release_charges_nothing(redis: Redis) -> None:
    budget = _budget(redis, 1.0)
    r = await budget.reserve(_id(), 3)
    await budget.settle(r, images=0, calls=0)
    usage = await budget.usage(TODAY)
    assert usage is not None
    assert (usage.spent_micros, usage.reserved_micros) == (0, 0)


async def test_fifty_concurrent_reservations_for_a_budget_of_one_job(redis: Redis) -> None:
    budget = _budget(redis, 0.117)
    results = await asyncio.gather(*(budget.reserve(_id(), 3) for _ in range(50)), return_exceptions=True)
    wins = [r for r in results if isinstance(r, BudgetReservation)]
    losses = [r for r in results if isinstance(r, AiBudgetExhausted)]
    assert (len(wins), len(losses)) == (1, 49)


async def test_next_utc_day_is_a_fresh_budget(redis: Redis) -> None:
    clock = FakeClock(NOON)
    budget = _budget(redis, 0.117, clock)
    await budget.reserve(_id(), 3)
    with pytest.raises(AiBudgetExhausted):
        await budget.reserve(_id(), 1)
    clock.set(NOON + timedelta(days=1))
    again = await budget.reserve(_id(), 3)
    assert again.day == date(2026, 12, 12)


async def test_job_reserved_before_midnight_is_charged_to_that_day(redis: Redis) -> None:
    clock = FakeClock(NOON)
    budget = _budget(redis, 1.0, clock)
    r = await budget.reserve(_id(), 1)
    clock.set(NOON + timedelta(days=1))
    await budget.settle(r, images=1, calls=1)
    assert (await budget.usage(TODAY)) is not None
    assert await budget.usage(date(2026, 12, 12)) is None


async def test_usage_none_for_an_empty_day_and_ttl_is_set(redis: Redis) -> None:
    budget = _budget(redis, 1.0)
    assert await budget.usage(TODAY) is None
    r = await budget.reserve(_id(), 1)
    ttl = await redis.ttl(f"ai:budget:{TODAY.isoformat()}")
    assert 0 < ttl <= 3 * 86400
    await budget.settle(r, images=1, calls=1)
    settled_ttl = await redis.ttl(f"ai:budget:{TODAY.isoformat()}:settled")
    assert 0 < settled_ttl <= 3 * 86400


async def test_zero_price_never_blocks(redis: Redis) -> None:
    budget = RedisAiBudget(redis, cap_usd=0.0, cost_per_image_usd=0.0, clock=FakeClock(NOON))
    for _ in range(5):
        await budget.reserve(_id(), 3)


async def test_redis_down_is_unavailable_for_every_operation() -> None:
    dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2, socket_timeout=0.2)
    budget = RedisAiBudget(dead, cap_usd=1.0, cost_per_image_usd=0.039, clock=FakeClock(NOON))
    reservation = BudgetReservation("job_x", TODAY, 1, 39000)
    try:
        with pytest.raises(AiBudgetUnavailable):
            await budget.reserve("job_x", 1)
        with pytest.raises(AiBudgetUnavailable):
            await budget.settle(reservation, images=1, calls=1)
        with pytest.raises(AiBudgetUnavailable):
            await budget.usage(TODAY)
    finally:
        await dead.aclose()
