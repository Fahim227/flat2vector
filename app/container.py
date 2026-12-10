from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING

from celery import Celery
from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.features.meta.adapters.checks import (
    DatabaseCheck,
    LocalStorageCheck,
    RedisCheck,
    StorageCheck,
    WorkerCheck,
)
from app.features.meta.ports import HealthCheck
from app.features.meta.service import ReadinessService
from app.features.meta.tasks import PING_QUEUE, PING_TASK_NAME
from app.features.uploads.adapters.heuristic_classifier import HeuristicImageClassifier
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.service import UploadService
from app.features.uploads.validation import default_validators
from app.shared.clock import SystemClock
from app.shared.config import Settings
from app.shared.db.session import create_engine, create_session_factory
from app.shared.ids import RandomIds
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


def build_resources(settings: Settings) -> Resources:
    """Build clients without connecting to anything."""
    engine = create_engine(settings)
    s3: S3Client | None = None
    storage_s3: S3Client | None = None
    storage: R2Storage | LocalStorage
    if settings.storage_backend == "r2":
        if settings.r2_bucket is None:
            raise ValueError("R2_BUCKET is required when STORAGE_BACKEND=r2")
        s3 = create_s3_client(settings)
        storage_s3 = create_s3_client(settings, read_timeout=30, max_attempts=3)
        storage = R2Storage(storage_s3, settings.r2_bucket)
    else:
        storage = LocalStorage(settings.local_storage_dir)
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
