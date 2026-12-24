"""Runs the real sketch2vector_v3.py through a real Celery worker, Postgres and Redis."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from celery.contrib.testing.worker import start_worker
from PIL import Image, ImageDraw
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.container import VectorSourceResolver
from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.adapters.redis_progress_bus import RedisProgressBus
from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.domain import ProgressEvent
from app.features.jobs.service import JobEventsService, JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.adapters.sql_repository import SqlSketchUnitOfWork
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import SourceRef
from app.features.vector_jobs.service import CreateVectorJob, VectorJobService
from app.shared.clock import SystemClock
from app.shared.config import Settings
from app.shared.db.session import create_session_factory
from app.shared.ids import RandomIds
from app.shared.storage.local import LocalStorage
from app.workers.config import QUEUE_VECTOR, create_celery
from tests.conftest import TEST_IP_SECRET
from tests.fakes import FakeRateLimiter

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]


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
        ip_hash_secret=TEST_IP_SECRET,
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
    redis = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    bus = RedisProgressBus(redis)
    try:
        service = VectorJobService(
            uow=partial(SqlJobsUnitOfWork, factory),
            resolver=VectorSourceResolver(
                partial(SqlUploadsUnitOfWork, factory), partial(SqlSketchUnitOfWork, factory), clock
            ),
            queue=CeleryJobQueue(celery),
            ids=RandomIds(),
            clock=clock,
            ttl=timedelta(hours=24),
            limiter=FakeRateLimiter(),
        )
        events_service = JobEventsService(
            JobQueryService(partial(SqlJobsUnitOfWork, factory), storage, clock), bus
        )
        job = await service.create(
            CreateVectorJob(SourceRef.upload(upload.id), "h" * 64)
        )  # queued before any worker runs
        events: list[ProgressEvent] = []
        async with bus.subscribe(job.id) as sub:
            with start_worker(celery, pool="solo", perform_ping_check=False, queues=[QUEUE_VECTOR]):
                async with asyncio.timeout(120):
                    async for ev in sub.events(1.0):
                        if ev is None:
                            continue
                        events.append(ev)
                        if ev.is_terminal:
                            break
        async with SqlJobsUnitOfWork(factory) as uow:
            current = await uow.jobs.get(job.id)
        assert current is not None
        status = current.status
        assert status is JobStatus.SUCCEEDED, current.error
        assert (current.stage, current.progress, current.attempts) == ("done", 100, 1)
        assert current.result is not None
        files = current.result["files"]
        assert set(files) == {"svg", "pdf", "eps", "png", "zip"}  # JSONB does not keep key order
        magic = {
            "svg": b"<?xml",
            "pdf": b"%PDF",
            "eps": b"%!PS-Adobe",
            "png": b"\x89PNG\r\n\x1a\n",
            "zip": b"PK",
        }
        for fmt, prefix in magic.items():
            assert files[fmt] == f"results/{job.id}/vector.{fmt}"
            assert (await storage.get(files[fmt])).startswith(prefix), fmt
        assert 0 <= current.result["accuracy"]["line_f1"] <= 1
        assert isinstance(current.result["layers"], list)

        assert [(e.type.value, e.status.value, e.stage, e.progress, e.message) for e in events] == [
            ("progress", "running", "preparing", 0, "Preparing"),
            ("progress", "running", "loading_source", 2, "Loading the image"),
            ("progress", "running", "starting_vectorizer", 4, "Starting the vectoriser"),
            ("progress", "running", "ink", 5, "Ink"),
            ("progress", "running", "centre_lines", 15, "Centre lines"),
            ("progress", "running", "stitching", 35, "Weights, stitching, details"),
            ("progress", "running", "curves", 60, "Curves"),
            ("progress", "running", "writing", 85, "Writing SVG"),
            ("progress", "running", "exporting", 90, "Exporting files"),
            ("progress", "running", "saving_files", 95, "Saving files"),
            ("completed", "succeeded", "done", 100, None),
        ]
        seqs = [e.seq for e in events]
        assert seqs == sorted(set(seqs))
        assert await bus.last(job.id) == events[-1]

        replay = await events_service.open(job.id, None)
        replayed = [ev async for ev in replay]
        assert replayed == [events[-1]]
    finally:
        await redis.aclose()
        celery.close()
        await engine.dispose()
