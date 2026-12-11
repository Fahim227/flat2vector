"""Concurrent idempotent creates against a real Postgres (the unique index settles the race)."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

import app.features.sketch_jobs.adapters.sql_repository  # noqa: F401  (registers SketchOptionRow for the FK)
from app.features.jobs.adapters.sql_repository import JobRow, SqlJobsUnitOfWork
from app.features.jobs.domain import IdempotencyConflict, Job
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import SourceImage, SourceRef, VectorOptions
from app.features.vector_jobs.service import CreateVectorJob, VectorJobService
from app.shared.clock import SystemClock
from app.shared.ids import RandomIds
from tests.conftest import TEST_IP_SECRET
from tests.fakes import FakeJobQueue, FakeRateLimiter, FakeSourceResolver, JobStore

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
UPLOAD_ID = "upl_" + "1".zfill(22)
IP = "h" * 64


@pytest.fixture
async def factory(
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
    engine: AsyncEngine = create_async_engine(database_url, pool_size=20)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    upload = Upload.new(
        id=UPLOAD_ID,
        filename="a.png",
        content_type="image/png",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.FLAT_SKETCH,
        kind=ImageKind.FLAT_SKETCH,
        confidence=0.9,
        sha256="a" * 64,
        client_ip_hash=IP,
        now=datetime.now(UTC),
        ttl=timedelta(hours=24),
    )
    async with SqlUploadsUnitOfWork(maker) as uow:
        if await uow.uploads.get(UPLOAD_ID) is None:  # the database is shared by the module
            await uow.uploads.add(upload)
            await uow.commit()
    yield maker
    await engine.dispose()


def _service(maker: async_sessionmaker[AsyncSession]) -> tuple[VectorJobService, FakeJobQueue]:
    queue = FakeJobQueue(JobStore())
    service = VectorJobService(
        uow=partial(SqlJobsUnitOfWork, maker),
        resolver=FakeSourceResolver({UPLOAD_ID: SourceImage(UPLOAD_ID, f"uploads/{UPLOAD_ID}/original.png")}),
        queue=queue,
        ids=RandomIds(),
        clock=SystemClock(),
        ttl=timedelta(hours=24),
        limiter=FakeRateLimiter(),
    )
    return service, queue


async def _rows(maker: async_sessionmaker[AsyncSession], key: str) -> int:
    async with maker() as session:
        count = await session.scalar(
            select(func.count()).select_from(JobRow).where(JobRow.idempotency_key == key)
        )
    return int(count or 0)


def _cmd(key: str, options: VectorOptions | None = None) -> CreateVectorJob:
    return CreateVectorJob(SourceRef.upload(UPLOAD_ID), IP, options or VectorOptions(), idempotency_key=key)


async def test_ten_concurrent_creates_with_one_key_make_one_job(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    service, queue = _service(factory)
    jobs = await asyncio.gather(*(service.create(_cmd("key-same")) for _ in range(10)))
    assert len({j.id for j in jobs}) == 1
    assert await _rows(factory, "key-same") == 1
    assert len(queue.enqueued) == 1


async def test_concurrent_creates_with_two_bodies_leave_one_row(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    service, queue = _service(factory)
    other = VectorOptions(detect_stitching=False)
    commands = [_cmd("key-mixed", other if i % 2 else None) for i in range(10)]
    results = await asyncio.gather(*(service.create(c) for c in commands), return_exceptions=True)
    jobs = [r for r in results if isinstance(r, Job)]
    conflicts = [r for r in results if isinstance(r, IdempotencyConflict)]
    assert len(jobs) + len(conflicts) == 10
    assert len({j.id for j in jobs}) == 1
    assert await _rows(factory, "key-mixed") == 1
    assert len(queue.enqueued) == 1
