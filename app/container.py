from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING

from celery import Celery
from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.adapters.redis_progress_bus import RedisProgressBus
from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.service import SSE_HEARTBEAT_S, JobEventsService, JobQueryService
from app.features.meta.adapters.checks import (
    DatabaseCheck,
    LocalStorageCheck,
    RedisCheck,
    StorageCheck,
    WorkerCheck,
)
from app.features.meta.ports import HealthCheck
from app.features.meta.schemas import ConfigOut, VectorOptionDefaultsOut, VectorOptionsConfigOut
from app.features.meta.service import ReadinessService
from app.features.meta.tasks import PING_QUEUE, PING_TASK_NAME
from app.features.uploads.adapters.heuristic_classifier import HeuristicImageClassifier
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import UPLOAD_ID_RE
from app.features.uploads.service import UploadService
from app.features.uploads.validation import default_validators
from app.features.vector_jobs.adapters.exporters import default_registry
from app.features.vector_jobs.adapters.sketch2vector_cli import Sketch2VectorCli
from app.features.vector_jobs.domain import ALL_FORMATS, SourceImage, VectorOptions
from app.features.vector_jobs.runner import VectorJobRunner
from app.features.vector_jobs.service import VectorJobService
from app.shared.clock import SystemClock
from app.shared.config import Settings, get_settings
from app.shared.db.session import create_engine, create_session_factory
from app.shared.errors import NotFound
from app.shared.ids import RandomIds
from app.shared.ports import Clock
from app.shared.storage.client import create_s3_client
from app.shared.storage.local import LocalStorage
from app.shared.storage.r2 import R2Storage
from app.workers.config import create_celery

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

READINESS_CHECK_TIMEOUT_S = 2.0  # per check, enforced by ReadinessService and WorkerCheck


@dataclass(frozen=True)
class Resources:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    celery: Celery
    s3: "S3Client | None"  # readiness client (short timeouts)
    storage_s3: "S3Client | None"  # object-storage client (read_timeout=30, max_attempts=3)
    storage: R2Storage | LocalStorage


def _build_storage(settings: Settings) -> tuple[R2Storage | LocalStorage, "S3Client | None"]:
    """The object store and, for r2, the S3 client behind it (read_timeout=30, max_attempts=3)."""
    if settings.storage_backend == "r2":
        if settings.r2_bucket is None:
            raise ValueError("R2_BUCKET is required when STORAGE_BACKEND=r2")
        storage_s3 = create_s3_client(settings, read_timeout=30, max_attempts=3)
        return R2Storage(storage_s3, settings.r2_bucket), storage_s3
    return LocalStorage(settings.local_storage_dir), None


def build_resources(settings: Settings) -> Resources:
    """Build clients without connecting to anything."""
    engine = create_engine(settings)
    s3: S3Client | None = None
    if settings.storage_backend == "r2":
        s3 = create_s3_client(settings)
    storage, storage_s3 = _build_storage(settings)
    return Resources(
        engine=engine,
        session_factory=create_session_factory(engine),
        redis=Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=2),
        celery=create_celery(settings),
        s3=s3,
        storage_s3=storage_s3,
        storage=storage,
    )


async def close_resources(resources: Resources) -> None:
    await resources.engine.dispose()
    await resources.redis.aclose()
    if resources.s3 is not None:
        resources.s3.close()
    if resources.storage_s3 is not None:
        resources.storage_s3.close()
    resources.celery.close()


def get_readiness_service(request: Request) -> ReadinessService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    storage: HealthCheck
    if resources.s3 is not None and settings.r2_bucket is not None:
        storage = StorageCheck(resources.s3, settings.r2_bucket)
    else:
        storage = LocalStorageCheck(settings.local_storage_dir)
    checks: list[HealthCheck] = [
        DatabaseCheck(resources.engine),
        RedisCheck(resources.redis),
        storage,
        WorkerCheck(resources.celery, PING_TASK_NAME, PING_QUEUE, READINESS_CHECK_TIMEOUT_S),
    ]
    return ReadinessService(checks, READINESS_CHECK_TIMEOUT_S)


def get_app_config() -> ConfigOut:
    defaults = VectorOptions().to_params()
    return ConfigOut(
        vector_options=VectorOptionsConfigOut(
            defaults=VectorOptionDefaultsOut(**defaults),
            formats=[f.value for f in ALL_FORMATS],
        )
    )


def get_upload_service(request: Request) -> UploadService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    return UploadService(
        uow=partial(SqlUploadsUnitOfWork, resources.session_factory),
        storage=resources.storage,
        signer=resources.storage,
        classifier=HeuristicImageClassifier(),
        validators=default_validators(),
        ids=RandomIds(),
        clock=SystemClock(),
        ttl=timedelta(hours=settings.file_ttl_hours),
    )


class UploadSourceResolver:
    """Finds the stored image behind an upload id (the vector-jobs feature never imports uploads)."""

    def __init__(self, uow: Callable[[], SqlUploadsUnitOfWork], clock: Clock) -> None:
        self._uow = uow
        self._clock = clock

    async def resolve(self, upload_id: str) -> SourceImage:
        if not UPLOAD_ID_RE.fullmatch(upload_id):
            raise NotFound("Upload not found")
        async with self._uow() as uow:
            upload = await uow.uploads.get(upload_id)
        if upload is None or upload.is_expired(self._clock.now()):
            raise NotFound("Upload not found")
        return SourceImage(upload_id=upload.id, storage_key=upload.storage_key)


def get_vector_job_service(request: Request) -> VectorJobService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    clock = SystemClock()
    return VectorJobService(
        uow=partial(SqlJobsUnitOfWork, resources.session_factory),
        resolver=UploadSourceResolver(partial(SqlUploadsUnitOfWork, resources.session_factory), clock),
        queue=CeleryJobQueue(resources.celery),
        ids=RandomIds(),
        clock=clock,
        ttl=timedelta(hours=settings.file_ttl_hours),
    )


def get_job_query_service(request: Request) -> JobQueryService:
    resources: Resources = request.app.state.resources
    return JobQueryService(
        uow=partial(SqlJobsUnitOfWork, resources.session_factory),
        signer=resources.storage,
        clock=SystemClock(),
    )


def get_job_events_service(request: Request) -> JobEventsService:
    resources: Resources = request.app.state.resources
    return JobEventsService(
        queries=get_job_query_service(request),
        bus=RedisProgressBus(resources.redis),
        heartbeat_s=SSE_HEARTBEAT_S,
    )


async def run_vector_job(job_id: str) -> None:
    """One worker task. A fresh engine per task: no pooled connection crosses a fork or an event loop."""
    settings = get_settings()
    engine = create_engine(settings, null_pool=True)
    storage, storage_s3 = _build_storage(settings)
    redis = Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=2)
    try:
        session_factory = create_session_factory(engine)
        clock = SystemClock()
        runner = VectorJobRunner(
            uow=partial(SqlJobsUnitOfWork, session_factory),
            clock=clock,
            bus=RedisProgressBus(redis),
            resolver=UploadSourceResolver(partial(SqlUploadsUnitOfWork, session_factory), clock),
            storage=storage,
            vectorizer=Sketch2VectorCli(settings.vectorizer_script),
            exporters=default_registry(),
        )
        await runner.run(job_id)
    finally:
        await redis.aclose()
        await engine.dispose()
        if storage_s3 is not None:
            storage_s3.close()
