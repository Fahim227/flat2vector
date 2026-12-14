import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.domain import Job, JobType
from app.features.maintenance.adapters.sql_retention import SqlRetentionUnitOfWork
from app.features.maintenance.service import RetentionCleaner
from app.features.sketch_jobs.adapters.sql_repository import SqlSketchUnitOfWork
from app.features.sketch_jobs.domain import SketchOption, SketchStyle
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.shared.clock import SystemClock
from app.shared.storage.local import LocalStorage
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
NOW = datetime.now(UTC).replace(microsecond=0)
PAST = NOW - timedelta(days=3)  # created then; expired 2 days ago with a 24 h ttl
_n = iter(range(1, 100_000))


def _files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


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
    engine: AsyncEngine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE jobs, uploads CASCADE"))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _upload(created: datetime) -> Upload:
    return Upload.new(
        id="upl_" + str(next(_n)).zfill(22),
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=4,
        height=4,
        declared_kind=DeclaredKind.PHOTO,
        kind=ImageKind.PHOTO,
        confidence=0.75,
        sha256="ab" * 32,
        client_ip_hash="cd" * 32,
        now=created,
        ttl=timedelta(hours=24),
    )


def _job(upload_id: str, created: datetime, job_type: JobType = JobType.VECTOR) -> Job:
    return Job.new(
        id="job_" + str(next(_n)).zfill(22),
        type=job_type,
        upload_id=upload_id,
        params={},
        client_ip_hash="cd" * 32,
        now=created,
        ttl=timedelta(hours=24),
    )


async def _add(factory: async_sessionmaker[AsyncSession], uploads: list[Upload], jobs: list[Job]) -> None:
    async with SqlUploadsUnitOfWork(factory) as uow:
        for u in uploads:
            await uow.uploads.add(u)
        await uow.commit()
    async with SqlJobsUnitOfWork(factory) as uow:
        for j in jobs:
            await uow.jobs.add(j)
        await uow.commit()


async def _count(factory: async_sessionmaker[AsyncSession], table: str) -> int:
    async with factory() as session:
        return int((await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())


def _cleaner(
    factory: async_sessionmaker[AsyncSession], storage: LocalStorage, batch: int = 200
) -> RetentionCleaner:
    return RetentionCleaner(
        partial(SqlRetentionUnitOfWork, factory), storage, SystemClock(), batch_size=batch
    )


async def test_expired_sketch_job_cascades_options_and_unlinks_vector_jobs(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    storage = LocalStorage(tmp_path)
    up = _upload(NOW)  # live upload
    sketch = _job(up.id, PAST, JobType.SKETCH)
    option = SketchOption.new(
        id="opt_" + str(next(_n)).zfill(22),
        job_id=sketch.id,
        style=SketchStyle.TECHNICAL,
        width=1,
        height=1,
        now=PAST,
    )
    live_vector = _job(up.id, NOW)
    live_vector.sketch_option_id = None
    await _add(factory, [up], [sketch, live_vector])
    async with SqlSketchUnitOfWork(factory) as uow:
        await uow.options.add(option)
        await uow.commit()
    async with factory() as session:
        await session.execute(
            text("UPDATE jobs SET sketch_option_id = :o WHERE id = :j"), {"o": option.id, "j": live_vector.id}
        )
        await session.commit()
    await storage.put(option.storage_key, b"png", "image/png")
    await storage.put(f"results/{sketch.id}/x", b"x", "text/plain")

    report = await _cleaner(factory, storage).run()

    assert (report.jobs, report.uploads) == (1, 0)
    assert await _count(factory, "sketch_options") == 0
    async with factory() as session:
        row = (
            await session.execute(
                text("SELECT sketch_option_id FROM jobs WHERE id = :j"), {"j": live_vector.id}
            )
        ).one()
    assert row[0] is None
    assert _files(tmp_path) == []


async def test_upload_kept_while_a_live_job_uses_it_then_deleted(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    storage = LocalStorage(tmp_path)
    used, unused = _upload(PAST), _upload(PAST)
    live = _job(used.id, NOW)
    await _add(factory, [used, unused], [live])
    await storage.put(used.storage_key, b"x", "image/jpeg")
    await storage.put(unused.storage_key, b"x", "image/jpeg")

    report = await _cleaner(factory, storage).run()
    assert (report.jobs, report.uploads) == (0, 1)
    assert await _count(factory, "uploads") == 1
    assert (await storage.get(used.storage_key)) == b"x"

    async with factory() as session:
        await session.execute(text("UPDATE jobs SET expires_at = :t"), {"t": PAST})
        await session.commit()
    report = await _cleaner(factory, storage).run()
    assert (report.jobs, report.uploads) == (1, 1)
    assert await _count(factory, "uploads") == 0
    assert _files(tmp_path) == []


async def test_a_row_locked_by_another_session_is_skipped_then_deleted_next_run(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    up = _upload(NOW)
    jobs = [_job(up.id, PAST), _job(up.id, PAST)]
    await _add(factory, [up], jobs)
    async with SqlJobsUnitOfWork(factory) as holder:
        assert await holder.jobs.get(jobs[0].id, for_update=True) is not None
        async with asyncio.timeout(10):
            report = await _cleaner(factory, LocalStorage(tmp_path)).run()
        assert report.jobs == 1
    assert (await _cleaner(factory, LocalStorage(tmp_path)).run()).jobs == 1
    assert await _count(factory, "jobs") == 0


async def test_two_concurrent_cleanups_delete_everything_once(
    factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    storage = LocalStorage(tmp_path)
    anchor = _upload(NOW)
    await _add(factory, [anchor], [])
    uploads = [_upload(PAST) for _ in range(450)]
    jobs = [_job(anchor.id, PAST) for _ in range(450)]
    await _add(factory, uploads, jobs)
    for j in jobs[:20]:
        await storage.put(f"results/{j.id}/vector.svg", b"x", "image/svg+xml")
    for u in uploads[:20]:
        await storage.put(u.storage_key, b"x", "image/jpeg")

    a, b = await asyncio.gather(_cleaner(factory, storage, 200).run(), _cleaner(factory, storage, 200).run())
    assert a.jobs + b.jobs == 450
    assert a.uploads + b.uploads == 450
    assert await _count(factory, "jobs") == 0
    assert await _count(factory, "uploads") == 1  # the live anchor
    assert _files(tmp_path) == []
