import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer

from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.domain import Job, JobError, JobType
from app.features.jobs.state_machine import JobStatus
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork  # registers UploadRow (FK)
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
_counter = iter(range(1, 10_000))


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest.fixture
async def session_factory(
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


async def _upload(factory: async_sessionmaker[AsyncSession]) -> str:
    uid = "upl_" + str(next(_counter)).zfill(22)
    upload = Upload.new(
        id=uid,
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.FLAT_SKETCH,
        kind=ImageKind.FLAT_SKETCH,
        confidence=0.75,
        sha256="ab" * 32,
        client_ip_hash="cd" * 32,
        now=NOW,
        ttl=timedelta(hours=24),
    )
    async with SqlUploadsUnitOfWork(factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()
    return uid


def _job(upload_id: str) -> Job:
    return Job.new(
        id="job_" + str(next(_counter)).zfill(22),
        type=JobType.VECTOR,
        upload_id=upload_id,
        params={"source": {"type": "upload", "upload_id": upload_id}},
        client_ip_hash="cd" * 32,
        now=NOW,
        ttl=timedelta(hours=24),
    )


async def test_roundtrip_with_jsonb_and_error(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = _job(await _upload(session_factory))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get(job.id) == job

    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.fail(JobError("vectorize_failed", "nope"), now=NOW + timedelta(seconds=3))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.save(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        loaded = await uow.jobs.get(job.id)
    assert loaded == job
    assert loaded is not None
    assert loaded.error == JobError("vectorize_failed", "nope")
    assert loaded.status is JobStatus.FAILED


async def test_result_jsonb_roundtrip(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = _job(await _upload(session_factory))
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.succeed({"files": {"svg": "k"}, "layers": {"garments": 2}, "accuracy": None}, now=NOW)
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()
    async with SqlJobsUnitOfWork(session_factory) as uow:
        loaded = await uow.jobs.get(job.id)
    assert loaded is not None
    assert loaded.result == {"files": {"svg": "k"}, "layers": {"garments": 2}, "accuracy": None}
    assert loaded.error is None


async def test_get_missing_returns_none(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get("job_" + "9" * 22) is None


async def test_for_update_blocks_a_second_locker(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = _job(await _upload(session_factory))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()

    async with SqlJobsUnitOfWork(session_factory) as first:
        assert await first.jobs.get(job.id, for_update=True) is not None

        async def second() -> None:
            async with SqlJobsUnitOfWork(session_factory) as uow:
                await uow.jobs.get(job.id, for_update=True)

        task = asyncio.create_task(second())
        done, _ = await asyncio.wait({task}, timeout=0.5)
        assert not done  # still waiting for the row lock
    await asyncio.wait_for(task, 5)  # released when the first transaction ends


async def test_after_commit_runs_on_commit_not_on_rollback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    seen: list[str] = []
    job = _job(await _upload(session_factory))
    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        uow.after_commit(lambda: seen.append("committed"))
    assert seen == []  # rolled back, never committed
    async with SqlJobsUnitOfWork(session_factory) as uow:
        assert await uow.jobs.get(job.id) is None

    async with SqlJobsUnitOfWork(session_factory) as uow:
        await uow.jobs.add(job)
        uow.after_commit(lambda: seen.append("committed"))
        await uow.commit()
    assert seen == ["committed"]
