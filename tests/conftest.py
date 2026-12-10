from collections.abc import AsyncIterator, Callable, Iterator, Sequence

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_readiness_service
from app.features.meta.ports import HealthCheck
from app.features.meta.service import ReadinessService
from app.main import create_app
from app.shared.config import Settings, get_settings

TEST_IP_SECRET = "t" * 32

ENV_VARS = (
    "DATABASE_URL",
    "REDIS_URL",
    "STORAGE_BACKEND",
    "R2_ENDPOINT",
    "R2_BUCKET",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "IP_HASH_SECRET",
    "FILE_TTL_HOURS",
    "LOCAL_STORAGE_DIR",
    "VECTORIZER_SCRIPT",
    "CORS_ORIGINS",
    "ENV",
    "LOG_LEVEL",
)


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost:5432/db",
        redis_url="redis://localhost:6379/0",
        r2_endpoint="http://localhost:9000",
        r2_bucket="test",
        r2_access_key_id="k",
        r2_secret_access_key="s",  # type: ignore[arg-type]
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
        cors_origins=["http://allowed.test"],
    )


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Delete every settings env var, then set the given ones."""

    def _set(**values: str) -> None:
        for name in ENV_VARS:
            monkeypatch.delenv(name, raising=False)
        for name, value in values.items():
            monkeypatch.setenv(name, value)

    return _set


@pytest.fixture
def make_app(test_settings: Settings) -> Callable[[Sequence[HealthCheck]], FastAPI]:
    def _make(checks: Sequence[HealthCheck]) -> FastAPI:
        app = create_app(test_settings)
        app.dependency_overrides[get_readiness_service] = lambda: ReadinessService(checks, 0.5)
        return app

    return _make


@pytest.fixture
async def client_for() -> AsyncIterator[Callable[..., httpx.AsyncClient]]:
    clients: list[httpx.AsyncClient] = []

    def _client(app: FastAPI, *, raise_app_exceptions: bool = True) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
        c = httpx.AsyncClient(transport=transport, base_url="http://test")
        clients.append(c)
        return c

    yield _client
    for c in clients:
        await c.aclose()
