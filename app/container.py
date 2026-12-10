from dataclasses import dataclass
from typing import TYPE_CHECKING

from celery import Celery
from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.features.meta.adapters.checks import (
    AlwaysUpCheck,
    DatabaseCheck,
    RedisCheck,
    StorageCheck,
    WorkerCheck,
)
from app.features.meta.ports import HealthCheck
from app.features.meta.service import ReadinessService
from app.features.meta.tasks import PING_QUEUE, PING_TASK_NAME
from app.shared.config import Settings
from app.shared.db.session import create_engine
from app.shared.storage.client import create_s3_client
from app.workers.config import create_celery

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

READINESS_CHECK_TIMEOUT_S = 2.0  # per check, enforced by ReadinessService and WorkerCheck


@dataclass(frozen=True)
class Resources:
    engine: AsyncEngine
    redis: Redis
    celery: Celery
    s3: "S3Client | None"


def build_resources(settings: Settings) -> Resources:
    """Build clients without connecting to anything."""
    return Resources(
        engine=create_engine(settings),
        redis=Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=2),
        celery=create_celery(settings),
        s3=create_s3_client(settings) if settings.storage_backend == "r2" else None,
    )


async def close_resources(resources: Resources) -> None:
    await resources.engine.dispose()
    await resources.redis.aclose()
    if resources.s3 is not None:
        resources.s3.close()
    resources.celery.close()


def get_readiness_service(request: Request) -> ReadinessService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    storage: HealthCheck
    if resources.s3 is not None and settings.r2_bucket is not None:
        storage = StorageCheck(resources.s3, settings.r2_bucket)
    else:
        storage = AlwaysUpCheck("storage")
    checks: list[HealthCheck] = [
        DatabaseCheck(resources.engine),
        RedisCheck(resources.redis),
        storage,
        WorkerCheck(resources.celery, PING_TASK_NAME, PING_QUEUE, READINESS_CHECK_TIMEOUT_S),
    ]
    return ReadinessService(checks, READINESS_CHECK_TIMEOUT_S)
