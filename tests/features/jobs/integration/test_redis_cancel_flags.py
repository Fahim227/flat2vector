import uuid

import pytest
import structlog
from redis.asyncio import Redis

from app.features.jobs.adapters.redis_cancel_flags import CANCEL_FLAG_TTL_S, RedisCancelFlags

pytestmark = pytest.mark.integration


async def test_flag_roundtrip_and_ttl(redis_url: str) -> None:
    redis = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    flags = RedisCancelFlags(redis)
    job_id = "job_" + uuid.uuid4().hex[:22]
    try:
        assert await flags.is_set(job_id) is False
        await flags.set(job_id)
        assert await flags.is_set(job_id) is True
        ttl = await redis.ttl(f"job:{job_id}:cancel")
        assert 0 < ttl <= CANCEL_FLAG_TTL_S
    finally:
        await redis.aclose()


async def test_unreachable_redis_never_raises() -> None:
    redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1, socket_timeout=1)
    flags = RedisCancelFlags(redis)
    try:
        with structlog.testing.capture_logs() as logs:
            assert await flags.is_set("job_x") is False
            await flags.set("job_x")
        assert [e["event"] for e in logs] == ["cancel_flag_unavailable"] * 2
    finally:
        await redis.aclose()
