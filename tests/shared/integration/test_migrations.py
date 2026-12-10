import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Inspector
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        yield pg.get_connection_url()


def _alembic_config() -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    return cfg


async def _inspect[T](url: str, fn: Callable[[Inspector], T]) -> T:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(lambda sync_conn: fn(inspect(sync_conn)))
    finally:
        await engine.dispose()


def _uploads_schema(insp: Inspector) -> tuple[bool, dict[str, bool], list[str]]:
    if not insp.has_table("uploads"):
        return False, {}, []
    nullable = {c["name"]: bool(c["nullable"]) for c in insp.get_columns("uploads")}
    indexes = [str(i["name"]) for i in insp.get_indexes("uploads")]
    return True, nullable, indexes


async def test_upgrade_head_then_downgrade_base(database_url: str, env: Callable[..., None]) -> None:
    env(
        DATABASE_URL=database_url,
        REDIS_URL="redis://localhost:6379/0",
        STORAGE_BACKEND="local",
        IP_HASH_SECRET=TEST_IP_SECRET,
    )
    cfg = _alembic_config()
    await asyncio.to_thread(command.upgrade, cfg, "head")
    exists, nullable, indexes = await _inspect(database_url, _uploads_schema)
    assert exists
    assert nullable["declared_kind"] is False
    assert not any(nullable.values())  # every column is NOT NULL
    assert "ix_uploads_expires_at" in indexes

    await asyncio.to_thread(command.downgrade, cfg, "base")
    exists, _, _ = await _inspect(database_url, _uploads_schema)
    assert not exists
