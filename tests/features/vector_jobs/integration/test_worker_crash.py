"""Kills a real Celery worker (whole process group, like a container kill) mid-job; another finishes it."""

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from app.container import VectorSourceResolver
from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.adapters.redis_progress_bus import RedisProgressBus
from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.domain import ProgressEvent
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.adapters.sql_repository import SqlSketchUnitOfWork
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import ExportFormat, SourceRef, VectorOptions
from app.features.vector_jobs.service import CreateVectorJob, VectorJobService
from app.shared.clock import SystemClock
from app.shared.config import Settings
from app.shared.db.session import create_session_factory
from app.shared.ids import RandomIds
from app.shared.storage.local import LocalStorage
from app.workers.config import create_celery
from tests.conftest import ENV_VARS, TEST_IP_SECRET
from tests.fakes import FakeRateLimiter
from tests.features.vector_jobs.fake_scripts import write_script
from tests.features.vector_jobs.integration.test_vector_job_worker import _flat_png

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[4]
VISIBILITY_S = 5


def _worker_env(database_url: str, redis_url: str, storage_dir: Path, script: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ENV_VARS}
    env.update(
        DATABASE_URL=database_url,
        REDIS_URL=redis_url,
        STORAGE_BACKEND="local",
        LOCAL_STORAGE_DIR=str(storage_dir),
        IP_HASH_SECRET=TEST_IP_SECRET,
        VECTORIZER_SCRIPT=str(script),
        CELERY_VISIBILITY_TIMEOUT_S=str(VISIBILITY_S),
        PYTHONPATH=str(REPO_ROOT),
    )
    env.setdefault("DYLD_FALLBACK_LIBRARY_PATH", "/opt/homebrew/lib")
    return env


def _start_worker(name: str, env: dict[str, str], cwd: Path) -> tuple[subprocess.Popen[bytes], Path]:
    log = cwd / f"{name}.log"
    cmd = [
        sys.executable, "-m", "celery", "-A", "app.workers.celery_app:celery_app", "worker",
        "-Q", "vector", "-P", "prefork", "-c", "1", "-n", f"{name}@%h", "--loglevel", "INFO",
    ]  # fmt: skip
    with log.open("wb") as out:
        proc = subprocess.Popen(
            cmd, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
        )
    return proc, log


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(10)


def _tail(log: Path, n: int = 80) -> str:
    return "\n".join(log.read_text(errors="replace").splitlines()[-n:]) if log.exists() else "(no log)"


@pytest.fixture
async def stack(
    database_url: str, redis_url: str, env: Callable[..., None], tmp_path: Path
) -> AsyncIterator[Redis]:
    env(
        DATABASE_URL=database_url, REDIS_URL=redis_url, STORAGE_BACKEND="local", IP_HASH_SECRET=TEST_IP_SECRET
    )
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    await asyncio.to_thread(command.upgrade, cfg, "head")
    redis = Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=2)
    await redis.flushdb()
    yield redis
    await redis.flushdb()  # no unacked message leaks into a later module sharing this DB index
    await redis.aclose()


async def test_killed_worker_job_is_finished_once_by_another_worker(
    database_url: str, redis_url: str, stack: Redis, tmp_path: Path
) -> None:
    storage_dir = tmp_path / "storage"
    storage = LocalStorage(storage_dir)
    script = write_script(tmp_path, "slow_ok")
    settings = Settings(
        database_url=database_url,
        redis_url=redis_url,
        storage_backend="local",
        local_storage_dir=storage_dir,
        ip_hash_secret=TEST_IP_SECRET,
    )
    engine = create_async_engine(database_url)
    factory = create_session_factory(engine)
    clock = SystemClock()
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
        now=datetime.now(UTC),
        ttl=timedelta(hours=24),
    )
    await storage.put(upload.storage_key, _flat_png(), "image/png")
    async with SqlUploadsUnitOfWork(factory) as up_uow:
        await up_uow.uploads.add(upload)
        await up_uow.commit()

    celery = create_celery(settings)
    bus = RedisProgressBus(stack)
    worker_env = _worker_env(database_url, redis_url, storage_dir, script)
    procs: list[subprocess.Popen[bytes]] = []
    logs: list[Path] = []
    events: list[ProgressEvent] = []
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
        formats = (ExportFormat.SVG,)
        job = await service.create(
            CreateVectorJob(SourceRef.upload(upload.id), "h" * 64, VectorOptions(formats=formats))
        )
        async with bus.subscribe(job.id) as sub:
            stream = sub.events(1.0)

            async def collect(until: Callable[[ProgressEvent], bool], timeout_s: float) -> None:
                async with asyncio.timeout(timeout_s):  # bounded: the redelivery sweep is periodic
                    async for ev in stream:
                        if ev is None:
                            continue
                        events.append(ev)
                        if until(ev):
                            return

            proc1, log1 = _start_worker("crash1", worker_env, tmp_path)
            procs.append(proc1)
            logs.append(log1)
            await collect(lambda e: e.stage == "centre_lines", 60)
            _kill_group(proc1)

            proc2, log2 = _start_worker("crash2", worker_env, tmp_path)
            procs.append(proc2)
            logs.append(log2)
            await collect(lambda e: e.is_terminal, 120)

            seen = len(events)
            await asyncio.sleep(3)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(1):
                    async for ev in stream:
                        if ev is not None:
                            events.append(ev)
            assert len(events) == seen, "events after the terminal one"

        async with SqlJobsUnitOfWork(factory) as uow:
            current = await uow.jobs.get(job.id)
        assert current is not None
        assert current.status is JobStatus.SUCCEEDED, current.error
        assert current.attempts == 2
        assert current.result is not None
        assert set(current.result["files"]) == {"svg"}
        for key in current.result["files"].values():
            assert await storage.get(key)
        terminals = [e for e in events if e.is_terminal]
        assert [e.type.value for e in terminals] == ["completed"]
    except BaseException:
        for log in logs:
            print(f"--- {log.name} (tail) ---\n{_tail(log)}")
        raise
    finally:
        for proc in procs:
            _kill_group(proc)
        celery.close()
        await engine.dispose()
