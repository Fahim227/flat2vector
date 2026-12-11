import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.features.jobs.adapters import sql_repository as _jobs  # noqa: F401  (registers JobRow for the FK)
from app.features.sketch_jobs.adapters.redis_budget import RedisAiBudget
from app.features.sketch_jobs.adapters.sql_repository import AiUsageDailyRow, SqlAiUsageRepository
from app.features.sketch_jobs.usage import AiUsageRollup
from tests.conftest import TEST_IP_SECRET
from tests.fakes import FakeClock

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
NOON = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 11)


@pytest.fixture
async def maker(
    database_url: str, env: Callable[..., None]
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    env(
        DATABASE_URL=database_url,
        REDIS_URL="redis://localhost:6379/0",
        STORAGE_BACKEND="local",
        IP_HASH_SECRET=TEST_IP_SECRET,
    )
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    engine: AsyncEngine = create_async_engine(database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def redis(redis_url: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    await client.flushdb()
    yield client
    await client.aclose()


async def _rows(maker: async_sessionmaker[AsyncSession]) -> dict[date, tuple[int, Decimal]]:
    async with maker() as session:
        rows = (await session.execute(select(AiUsageDailyRow))).scalars().all()
    return {r.day: (r.calls, r.estimated_cost_usd) for r in rows}


async def test_counters_become_one_row_per_day_and_rerun_updates_in_place(
    maker: async_sessionmaker[AsyncSession], redis: Redis
) -> None:
    clock = FakeClock(NOON)
    budget = RedisAiBudget(redis, cap_usd=5.0, cost_per_image_usd=0.039, clock=clock)
    rollup = AiUsageRollup(budget, SqlAiUsageRepository(maker), clock)
    assert await rollup.run() == []
    assert await _rows(maker) == {}  # no counters, no row

    r = await budget.reserve("job_a", 3)
    await budget.settle(r, images=2, calls=3)
    assert await rollup.run() == [TODAY]
    assert await _rows(maker) == {TODAY: (3, Decimal("0.0780"))}

    r2 = await budget.reserve("job_b", 1)
    await budget.settle(r2, images=1, calls=1)
    await rollup.run()
    assert await _rows(maker) == {TODAY: (4, Decimal("0.1170"))}
