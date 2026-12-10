"""Runs the real sketch2vector_v3.py through a real Celery worker, Postgres and Redis."""

import asyncio
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from celery.contrib.testing.worker import start_worker
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from app.container import UploadSourceResolver
from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.state_machine import JobStatus
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.service import CreateVectorJob, VectorJobService
from app.shared.clock import SystemClock
from app.shared.config import Settings
from app.shared.db.session import create_session_factory
from app.shared.ids import RandomIds
from app.shared.storage.local import LocalStorage
from app.workers.config import QUEUE_VECTOR, create_celery
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest.fixture(scope="module")
def redis_url() -> Iterator[str]:
    with RedisContainer("redis:7-alpine") as container:
        yield f"redis://{container.get_container_host_ip()}:{container.get_exposed_port(6379)}/0"


def _flat_png() -> bytes:
    im = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(im).rectangle((60, 50, 340, 250), outline="black", width=4)
    out = BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


async def test_job_runs_through_real_worker_and_script(
    database_url: str, redis_url: str, env: Callable[..., None], tmp_path: Path
) -> None:
    env(
        DATABASE_URL=database_url,
        REDIS_URL=redis_url,
        STORAGE_BACKEND="local",
        LOCAL_STORAGE_DIR=str(tmp_path),
        IP_HASH_SECRET=TEST_IP_SECRET,
    )
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    await asyncio.to_thread(command.upgrade, cfg, "head")

    settings = Settings(
        database_url=database_url,
        redis_url=redis_url,
        storage_backend="local",
        local_storage_dir=tmp_path,
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )
    engine = create_async_engine(database_url)
    factory = create_session_factory(engine)
    storage = LocalStorage(tmp_path)
    clock = SystemClock()
    now = datetime.now(UTC)
    upload = Upload.new(
        id="upl_" + "1".zfill(22),
        filename="box.png",
        content_type="image/png",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.FLAT_SKETCH,
        kind=ImageKind.FLAT_SKETCH,
        confidence=0.9,
        sha256="a" * 64,
        client_ip_hash="h" * 64,
        now=now,
        ttl=timedelta(hours=24),
    )
    await storage.put(upload.storage_key, _flat_png(), "image/png")
    async with SqlUploadsUnitOfWork(factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()

    celery = create_celery(settings)
    try:
        service = VectorJobService(
            uow=partial(SqlJobsUnitOfWork, factory),
            resolver=UploadSourceResolver(partial(SqlUploadsUnitOfWork, factory), clock),
            queue=CeleryJobQueue(celery),
            ids=RandomIds(),
            clock=clock,
            ttl=timedelta(hours=24),
        )
        with start_worker(celery, pool="solo", perform_ping_check=False, queues=[QUEUE_VECTOR]):
            job = await service.create(CreateVectorJob(upload.id, "h" * 64))
            deadline = time.monotonic() + 90
            status = JobStatus.QUEUED
            while time.monotonic() < deadline:
                async with SqlJobsUnitOfWork(factory) as uow:
                    current = await uow.jobs.get(job.id)
                assert current is not None
                status = current.status
                if status.is_terminal:
                    break
                await asyncio.sleep(1)
        assert status is JobStatus.SUCCEEDED, current.error
        assert (current.stage, current.progress, current.attempts) == ("done", 100, 1)
        assert current.result is not None
        key = current.result["files"]["svg"]
        assert key == f"results/{job.id}/vector.svg"
        assert (await storage.get(key)).startswith(b"<?xml")
        assert current.result["accuracy"] is None
    finally:
        celery.close()
        await engine.dispose()
