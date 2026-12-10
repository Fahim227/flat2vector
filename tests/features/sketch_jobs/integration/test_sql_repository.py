import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.container import PhotoSourceResolver, VectorSourceResolver
from app.features.jobs.adapters.sql_repository import JobRow, SqlJobsUnitOfWork
from app.features.jobs.domain import Job, JobType
from app.features.sketch_jobs.adapters.sql_repository import SketchOptionRow, SqlSketchUnitOfWork
from app.features.sketch_jobs.domain import PhotoSource, SketchOption, SketchStyle
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import SourceImage, SourceRef
from app.shared.errors import NotFound
from tests.conftest import TEST_IP_SECRET
from tests.fakes import FakeClock

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
_counter = iter(range(1, 10_000))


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


def _id(prefix: str) -> str:
    return f"{prefix}_" + str(next(_counter)).zfill(22)


async def _upload(factory: async_sessionmaker[AsyncSession]) -> Upload:
    upload = Upload.new(
        id=_id("upl"),
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.PHOTO,
        kind=ImageKind.PHOTO,
        confidence=0.75,
        sha256="ab" * 32,
        client_ip_hash="cd" * 32,
        now=NOW,
        ttl=timedelta(hours=24),
    )
    async with SqlUploadsUnitOfWork(factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()
    return upload


async def _job(
    factory: async_sessionmaker[AsyncSession],
    upload: Upload,
    job_type: JobType = JobType.SKETCH,
    sketch_option_id: str | None = None,
) -> Job:
    job = Job.new(
        id=_id("job"),
        type=job_type,
        upload_id=upload.id,
        params={},
        client_ip_hash="cd" * 32,
        now=NOW,
        ttl=timedelta(hours=24),
        sketch_option_id=sketch_option_id,
    )
    async with SqlJobsUnitOfWork(factory) as uow:
        await uow.jobs.add(job)
        await uow.commit()
    return job


def _option(job: Job, style: SketchStyle) -> SketchOption:
    return SketchOption.new(id=_id("opt"), job_id=job.id, style=style, width=1024, height=1024, now=NOW)


async def _add(factory: async_sessionmaker[AsyncSession], *options: SketchOption) -> None:
    async with SqlSketchUnitOfWork(factory) as uow:
        for option in options:
            await uow.options.add(option)
        await uow.commit()


async def test_add_get_and_lookups(session_factory: async_sessionmaker[AsyncSession]) -> None:
    job = await _job(session_factory, await _upload(session_factory))
    bold, tech, clean = (
        _option(job, s) for s in (SketchStyle.BOLD, SketchStyle.TECHNICAL, SketchStyle.CLEAN)
    )
    await _add(session_factory, bold, tech, clean)
    async with SqlSketchUnitOfWork(session_factory) as uow:
        assert await uow.options.get(bold.id) == bold
        assert await uow.options.get("opt_" + "9" * 22) is None
        assert await uow.options.get_for_style(job.id, SketchStyle.CLEAN) == clean
        other = await _job(session_factory, await _upload(session_factory))
        assert await uow.options.get_for_style(other.id, SketchStyle.CLEAN) is None
        assert await uow.options.list_for_job(job.id) == [tech, clean, bold]  # canonical order
        assert await uow.options.list_for_job(other.id) == []


async def test_a_style_can_only_be_stored_once_per_job(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    job = await _job(session_factory, await _upload(session_factory))
    await _add(session_factory, _option(job, SketchStyle.BOLD))
    with pytest.raises(IntegrityError):
        await _add(session_factory, _option(job, SketchStyle.BOLD))


async def test_deleting_a_job_cascades_to_its_options(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    job = await _job(session_factory, await _upload(session_factory))
    option = _option(job, SketchStyle.BOLD)
    await _add(session_factory, option)
    async with session_factory() as session:
        row = await session.get(JobRow, job.id)
        assert row is not None
        await session.delete(row)
        await session.commit()
    async with SqlSketchUnitOfWork(session_factory) as uow:
        assert await uow.options.get(option.id) is None


async def test_deleting_an_option_nulls_the_vector_jobs_reference(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload = await _upload(session_factory)
    sketch_job = await _job(session_factory, upload)
    option = _option(sketch_job, SketchStyle.BOLD)
    await _add(session_factory, option)
    vector_job = await _job(session_factory, upload, JobType.VECTOR, sketch_option_id=option.id)
    async with SqlJobsUnitOfWork(session_factory) as uow:
        loaded = await uow.jobs.get(vector_job.id)
    assert loaded is not None
    assert loaded.sketch_option_id == option.id
    async with session_factory() as session:
        row = await session.get(SketchOptionRow, option.id)
        assert row is not None
        await session.delete(row)
        await session.commit()
        ref = (
            await session.execute(select(JobRow.sketch_option_id).where(JobRow.id == vector_job.id))
        ).scalar()
    assert ref is None


async def test_resolvers_against_the_real_database(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload = await _upload(session_factory)
    job = await _job(session_factory, upload)
    option = _option(job, SketchStyle.CLEAN)
    await _add(session_factory, option)
    clock = FakeClock(NOW)
    uploads = lambda: SqlUploadsUnitOfWork(session_factory)  # noqa: E731
    sketches = lambda: SqlSketchUnitOfWork(session_factory)  # noqa: E731
    photos = PhotoSourceResolver(uploads, clock)
    vector = VectorSourceResolver(uploads, sketches, clock)

    assert await photos.resolve(upload.id) == PhotoSource(upload.id, upload.storage_key)
    assert await vector.resolve(SourceRef.upload(upload.id)) == SourceImage(upload.id, upload.storage_key)
    assert await vector.resolve(SourceRef.sketch_option(option.id)) == SourceImage(
        upload.id, option.storage_key, option.id
    )
    with pytest.raises(NotFound, match="Sketch option not found"):
        await vector.resolve(SourceRef.sketch_option("opt_" + "9" * 22))

    clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound, match="Upload not found"):
        await photos.resolve(upload.id)
    with pytest.raises(NotFound, match="Sketch option not found"):
        await vector.resolve(SourceRef.sketch_option(option.id))
