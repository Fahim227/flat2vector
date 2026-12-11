"""Runs the sketch chord through a real Celery worker, Postgres, Redis and local storage.

The generator is scripted: nothing here calls the network.
"""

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
from PIL import Image
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app import container
from app.container import PhotoSourceResolver
from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.adapters.redis_progress_bus import RedisProgressBus
from app.features.jobs.domain import ProgressEvent
from app.features.jobs.schemas import JobOut
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs import tasks
from app.features.sketch_jobs.adapters.redis_budget import RedisAiBudget
from app.features.sketch_jobs.adapters.sql_repository import SqlSketchUnitOfWork
from app.features.sketch_jobs.domain import AiRefused, AiUnavailable, SketchParams, SketchStyle
from app.features.sketch_jobs.service import CreateSketchJob, SketchJobService
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.shared.clock import SystemClock
from app.shared.config import Settings
from app.shared.db.session import create_session_factory
from app.shared.ids import RandomIds
from app.shared.storage.local import LocalStorage
from app.workers.config import QUEUE_AI, create_celery
from tests.conftest import TEST_IP_SECRET
from tests.fakes import FakeRateLimiter, ScriptedSketchGenerator

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]


def _jpeg() -> bytes:
    out = BytesIO()
    Image.new("RGB", (640, 480), (90, 40, 40)).save(out, format="JPEG")
    return out.getvalue()


async def test_sketch_chord_runs_through_a_real_worker(
    database_url: str,
    redis_url: str,
    env: Callable[..., None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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

    generator = ScriptedSketchGenerator(
        {SketchStyle.CLEAN: [AiUnavailable("x")], SketchStyle.BOLD: [AiRefused("no")]}
    )
    monkeypatch.setattr(container, "build_sketch_generator", lambda settings: (generator, 0.039))
    monkeypatch.setattr(tasks, "SKETCH_RETRY_BACKOFF_S", (0, 0, 0))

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
    upload = Upload.new(
        id="upl_" + "1".zfill(22),
        filename="photo.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=640,
        height=480,
        declared_kind=DeclaredKind.PHOTO,
        kind=ImageKind.PHOTO,
        confidence=0.9,
        sha256="a" * 64,
        client_ip_hash="h" * 64,
        now=datetime.now(UTC),
        ttl=timedelta(hours=24),
    )
    await storage.put(upload.storage_key, _jpeg(), "image/jpeg")
    async with SqlUploadsUnitOfWork(factory) as uow:
        await uow.uploads.add(upload)
        await uow.commit()

    celery = create_celery(settings)
    redis = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    bus = RedisProgressBus(redis)
    budget = RedisAiBudget(redis, cap_usd=5.0, cost_per_image_usd=0.039, clock=clock)
    try:
        service = SketchJobService(
            uow=partial(SqlSketchUnitOfWork, factory),
            photos=PhotoSourceResolver(partial(SqlUploadsUnitOfWork, factory), clock),
            queue=CeleryJobQueue(celery),
            ids=RandomIds(),
            clock=clock,
            ttl=timedelta(hours=24),
            ai_enabled=True,
            limiter=FakeRateLimiter(),
            budget=budget,
        )
        job = await service.create(CreateSketchJob(upload.id, "h" * 64, SketchParams()))
        events: list[ProgressEvent] = []
        async with bus.subscribe(job.id) as sub:
            with start_worker(celery, pool="solo", perform_ping_check=False, queues=[QUEUE_AI]):
                async with asyncio.timeout(60):
                    async for ev in sub.events(1.0):
                        if ev is None:
                            continue
                        events.append(ev)
                        if ev.is_terminal:
                            break
        async with SqlSketchUnitOfWork(factory) as uow:
            current = await uow.jobs.get(job.id)
            options = await uow.options.list_for_job(job.id)
        assert current is not None
        assert current.status is JobStatus.SUCCEEDED, current.error
        assert [o.style for o in options] == [SketchStyle.TECHNICAL, SketchStyle.CLEAN]
        for option in options:
            data = await storage.get(option.storage_key)
            assert Image.open(BytesIO(data)).size == (1024, 1024)
        assert current.result is not None
        assert current.result["failed_styles"] == ["bold"]
        assert current.result["usage"] == {"calls": 4, "images": 2, "estimated_cost_usd": 0.078}
        usage = await budget.usage(datetime.now(UTC).date())
        assert usage is not None
        assert (usage.images, usage.spent_micros, usage.reserved_micros) == (2, 78000, 0)
        assert usage.calls == 4

        shape = [(e.type.value, e.stage, e.progress) for e in events]
        assert shape[0] == ("progress", "generating", 10)
        assert shape[1:-1] == [("progress", "generating", p) for p in sorted(p for _, _, p in shape[1:-1])]
        assert len(shape) == 5
        assert shape[-2][2] == 88
        assert shape[-1] == ("completed", "done", 100)
        seqs = [e.seq for e in events]
        assert seqs == sorted(set(seqs))
        assert await bus.last(job.id) == events[-1]

        body = JobOut.from_domain(current, sign=storage.signed_url)
        assert body.result is not None
        assert [o.style for o in body.result.options] == ["technical", "clean"]  # type: ignore[union-attr]
        assert all(o.image_url for o in body.result.options)  # type: ignore[union-attr]
    finally:
        await redis.aclose()
        celery.close()
        await engine.dispose()
