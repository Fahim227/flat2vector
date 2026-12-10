import asyncio
import time
import uuid

import pytest
from redis.asyncio import Redis

from app.features.jobs.adapters.redis_progress_bus import RedisProgressBus, encode
from app.features.jobs.ports import ProgressBusUnavailable
from tests.features.jobs.progress_bus_contract import check_progress_bus_contract, make_event

pytestmark = pytest.mark.integration


async def test_redis_bus_satisfies_contract_and_stores_last_with_ttl(redis_url: str) -> None:
    redis = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    bus = RedisProgressBus(redis)
    job_id = "job_" + uuid.uuid4().hex[:22]
    try:
        await check_progress_bus_contract(bus, job_id)

        for key in (f"job:{job_id}:last", f"job:{job_id}:seq"):
            ttl = await redis.ttl(key)
            assert 3500 < ttl <= 3600, (key, ttl)
        last = await bus.last(job_id)
        assert last is not None
        assert await redis.get(f"job:{job_id}:last") == encode(last).encode("utf-8")

        numsub = 1
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            numsub = dict(await redis.pubsub_numsub(f"job:{job_id}"))[f"job:{job_id}".encode()]
            if numsub == 0:
                break
            await asyncio.sleep(0.1)
        assert numsub == 0
    finally:
        await redis.aclose()


async def test_malformed_last_is_treated_as_missing(redis_url: str) -> None:
    redis = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    job_id = "job_" + uuid.uuid4().hex[:22]
    try:
        await redis.set(f"job:{job_id}:last", "not|valid")
        assert await RedisProgressBus(redis).last(job_id) is None
    finally:
        await redis.aclose()


async def test_unreachable_redis_raises_progress_bus_unavailable() -> None:
    redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1, socket_timeout=2)
    bus = RedisProgressBus(redis)
    start = time.perf_counter()
    try:
        with pytest.raises(ProgressBusUnavailable):
            await bus.publish("job_x", make_event("ink", 5))
        with pytest.raises(ProgressBusUnavailable):
            await bus.last("job_x")
        with pytest.raises(ProgressBusUnavailable):
            async with bus.subscribe("job_x"):
                pass
    finally:
        await redis.aclose()
    assert time.perf_counter() - start < 3.0
