import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer

from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)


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


_counter = iter(range(1, 10_000))


def _upload(**overrides: object) -> Upload:
    uid = "upl_" + str(next(_counter)).zfill(22)
    args: dict[str, object] = {
        "id": uid,
        "filename": "jacket.jpg",
        "content_type": "image/jpeg",
        "size_bytes": 12345,
        "width": 1376,
        "height": 768,
        "declared_kind": DeclaredKind.PHOTO,
        "kind": ImageKind.FLAT_SKETCH,
        "confidence": 0.75,  # exactly representable as float32 (REAL column)
        "sha256": "ab" * 32,
        "client_ip_hash": "cd" * 32,
        "now": NOW,
        "ttl": timedelta(hours=24),
    }
    args.update(overrides)
    return Upload.new(**args)  # type: ignore[arg-type]


async def test_add_commit_then_get_roundtrips(session_factory: async_sessionmaker[AsyncSession]) -> None:
    upload = _upload()
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        loaded = await uow.uploads.get(upload.id)
    assert loaded == upload
    assert loaded is not None
    assert loaded.declared_kind is DeclaredKind.PHOTO
    assert loaded.detected_kind is ImageKind.FLAT_SKETCH
    assert loaded.created_at.tzinfo is not None
    assert loaded.expires_at == NOW + timedelta(hours=24)


async def test_unknown_detected_kind_roundtrips(session_factory: async_sessionmaker[AsyncSession]) -> None:
    upload = _upload(kind=ImageKind.PHOTO, confidence=0.5)
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        loaded = await uow.uploads.get(upload.id)
    assert loaded is not None
    assert loaded.detected_kind is ImageKind.UNKNOWN


async def test_get_missing_returns_none(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        assert await uow.uploads.get("upl_" + "9" * 22) is None


async def test_add_without_commit_is_rolled_back(session_factory: async_sessionmaker[AsyncSession]) -> None:
    upload = _upload()
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        await uow.uploads.add(upload)
        await uow.session.flush()  # reaches the database, but is never committed
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        assert await uow.uploads.get(upload.id) is None


async def test_exception_inside_block_rolls_back_and_propagates(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    upload = _upload()
    with pytest.raises(RuntimeError, match="boom"):
        async with SqlUploadsUnitOfWork(session_factory) as uow:
            await uow.uploads.add(upload)
            await uow.session.flush()
            raise RuntimeError("boom")
    async with SqlUploadsUnitOfWork(session_factory) as uow:
        assert await uow.uploads.get(upload.id) is None
