import itertools
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Sequence

import httpx
import pytest
import redis
from fastapi import FastAPI
from sqlalchemy.engine import make_url
from testcontainers.community.minio import MinioContainer
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from app.container import get_readiness_service
from app.features.meta.ports import HealthCheck
from app.features.meta.service import ReadinessService
from app.main import create_app
from app.shared.config import Settings, get_settings

TEST_IP_SECRET = "t" * 32

# MinIO build pinned by digest (docker-compose.yml uses the same reference).
MINIO_IMAGE = (
    "cgr.dev/chainguard/minio@sha256:f0c756e741c11dc1f85618403c28c39915cd5618ce41437aac80dfdfc4579d6d"
)
MINIO_ACCESS_KEY = "minioadmin"
MINIO_SECRET_KEY = "minioadmin"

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
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "AI_ENABLED",
    "AI_COST_PER_IMAGE_USD",
    "AI_DAILY_BUDGET_USD",
    "RATE_LIMIT_UPLOADS_PER_HOUR",
    "RATE_LIMIT_SKETCH_JOBS_PER_DAY",
    "RATE_LIMIT_VECTOR_JOBS_PER_HOUR",
    "RATE_LIMIT_READS_PER_MINUTE",
    "CELERY_VISIBILITY_TIMEOUT_S",
    "SENTRY_DSN",
    "METRICS_PORT",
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
        r2_secret_access_key="s",
        ip_hash_secret=TEST_IP_SECRET,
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


# Shared integration containers: started lazily, only when an integration test asks for them.
# One Postgres, one Redis, one MinIO for the whole session; each module gets a fresh database
# and its own Redis DB index.


@pytest.fixture(scope="session")
def pg_container() -> Iterator[PostgresContainer]:
    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        yield pg


@pytest.fixture(scope="module")
def database_url(pg_container: PostgresContainer) -> Iterator[str]:
    name = f"t_{uuid.uuid4().hex[:12]}"
    user, admin_db = pg_container.username, pg_container.dbname

    def psql(statement: str) -> None:
        result = pg_container.exec(
            ["psql", "-U", user, "-d", admin_db, "-v", "ON_ERROR_STOP=1", "-c", statement]
        )
        assert result.exit_code == 0, result.output

    psql(f'CREATE DATABASE "{name}"')
    try:
        url = make_url(pg_container.get_connection_url()).set(database=name)
        yield url.render_as_string(hide_password=False)
    finally:
        psql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def redis_container() -> Iterator[RedisContainer]:
    with RedisContainer("redis:7-alpine") as container:
        yield container


_redis_db_indexes = itertools.count(0)


@pytest.fixture(scope="module")
def redis_url(redis_container: RedisContainer) -> str:
    index = next(_redis_db_indexes) % 16
    host = redis_container.get_container_host_ip()
    port = redis_container.get_exposed_port(6379)
    client = redis.Redis(host=host, port=int(port), db=index)
    try:
        client.flushdb()
    finally:
        client.close()
    return f"redis://{host}:{port}/{index}"


@pytest.fixture(scope="session")
def minio_container() -> Iterator[MinioContainer]:
    container = MinioContainer(image=MINIO_IMAGE, access_key=MINIO_ACCESS_KEY, secret_key=MINIO_SECRET_KEY)
    container.with_env("MINIO_ROOT_USER", MINIO_ACCESS_KEY)
    container.with_env("MINIO_ROOT_PASSWORD", MINIO_SECRET_KEY)
    with container:
        yield container


@pytest.fixture(scope="session")
def minio_endpoint(minio_container: MinioContainer) -> str:
    return f"http://{minio_container.get_config()['endpoint']}"
