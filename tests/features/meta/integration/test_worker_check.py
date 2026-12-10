import time
from collections.abc import Iterator

import pytest
from celery.contrib.testing.worker import start_worker
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from testcontainers.community.redis import RedisContainer

from app.features.meta.adapters.checks import RedisCheck, WorkerCheck
from app.features.meta.tasks import PING_QUEUE, PING_TASK_NAME
from app.shared.config import Settings
from app.workers.config import create_celery
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    with RedisContainer("redis:7-alpine") as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


def _settings(redis_url: str) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url=redis_url,
        storage_backend="local",
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


async def test_ping_round_trips_through_real_worker(redis_url: str) -> None:
    app = create_celery(_settings(redis_url))
    with start_worker(app, pool="solo", perform_ping_check=False, queues=[PING_QUEUE]):
        check = WorkerCheck(app, PING_TASK_NAME, PING_QUEUE, timeout_s=5.0)
        assert await check.check() is True


async def test_worker_check_false_without_worker(redis_url: str) -> None:
    app = create_celery(_settings(redis_url))
    check = WorkerCheck(app, PING_TASK_NAME, PING_QUEUE, timeout_s=1.0)
    start = time.perf_counter()
    try:
        result = await check.check()
    except Exception:  # celery.exceptions.TimeoutError is what a missing worker produces
        result = False
    assert result is False
    assert time.perf_counter() - start < 3.0


async def test_redis_check_up_and_down(redis_url: str) -> None:
    up = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    down = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1, socket_timeout=2)
    try:
        assert await RedisCheck(up).check() is True
        with pytest.raises(RedisConnectionError):
            await RedisCheck(down).check()
    finally:
        await up.aclose()
        await down.aclose()
