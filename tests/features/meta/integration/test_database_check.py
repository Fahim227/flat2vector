import time
from collections.abc import Iterator

import pytest
from testcontainers.community.postgres import PostgresContainer

from app.features.meta.adapters.checks import DatabaseCheck
from app.shared.config import Settings
from app.shared.db.session import create_engine
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        yield pg.get_connection_url()


def _settings(database_url: str) -> Settings:
    return Settings(
        database_url=database_url,
        redis_url="redis://localhost:6379/0",
        storage_backend="local",
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


async def test_database_check_up(database_url: str) -> None:
    engine = create_engine(_settings(database_url))
    try:
        assert await DatabaseCheck(engine).check() is True
    finally:
        await engine.dispose()


async def test_database_check_raises_fast_when_unreachable() -> None:
    engine = create_engine(_settings("postgresql+asyncpg://u:p@127.0.0.1:1/db"))
    start = time.perf_counter()
    try:
        with pytest.raises(OSError):
            await DatabaseCheck(engine).check()
    finally:
        await engine.dispose()
    assert time.perf_counter() - start < 3.0
