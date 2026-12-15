import contextlib
import dataclasses
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any

import structlog
from celery import Celery
from fastapi import Depends, Request
from prometheus_client import CollectorRegistry, multiprocess
from redis import Redis as SyncRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.adapters.prometheus_metrics import PrometheusJobMetrics
from app.features.jobs.adapters.prometheus_metrics import init_series as init_job_series
from app.features.jobs.adapters.redis_cancel_flags import RedisCancelFlags
from app.features.jobs.adapters.redis_progress_bus import RedisProgressBus
from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.jobs.metrics import JobStoppedMetrics
from app.features.jobs.service import SSE_HEARTBEAT_S, JobCancelService, JobEventsService, JobQueryService
from app.features.jobs.stopping import JobStopNotifier
from app.features.maintenance.adapters.sql_retention import SqlRetentionUnitOfWork
from app.features.maintenance.service import RetentionCleaner, StuckJobSweeper
from app.features.meta.adapters.checks import (
    DatabaseCheck,
    LocalStorageCheck,
    RedisCheck,
    StorageCheck,
    WorkerCheck,
)
from app.features.meta.adapters.queue_metrics import QueueLengthCollector
from app.features.meta.ports import HealthCheck
from app.features.meta.schemas import (
    ConfigOut,
    SketchJobsConfigOut,
    VectorOptionDefaultsOut,
    VectorOptionsConfigOut,
)
from app.features.meta.service import ReadinessService
from app.features.meta.tasks import PING_QUEUE, PING_TASK_NAME
from app.features.sketch_jobs.adapters.budget_metrics import AiBudgetCollector
from app.features.sketch_jobs.adapters.fake import FakeSketchGenerator
from app.features.sketch_jobs.adapters.gemini import GeminiSketchGenerator
from app.features.sketch_jobs.adapters.metered import MeteredSketchGenerator
from app.features.sketch_jobs.adapters.metered import init_series as init_generator_series
from app.features.sketch_jobs.adapters.redis_budget import RedisAiBudget
from app.features.sketch_jobs.adapters.sql_repository import SqlAiUsageRepository, SqlSketchUnitOfWork
from app.features.sketch_jobs.budget_release import SketchBudgetRelease
from app.features.sketch_jobs.domain import (
    ALL_GARMENTS,
    ALL_STYLES,
    OPTION_ID_RE,
    PhotoSource,
    SketchParams,
    SketchStyle,
)
from app.features.sketch_jobs.ports import AiBudget, SketchGenerator
from app.features.sketch_jobs.prompt import PromptBuilder
from app.features.sketch_jobs.runner import SketchJobRunner
from app.features.sketch_jobs.service import SketchJobService, SketchOptionQueryService
from app.features.sketch_jobs.usage import AiUsageRollup
from app.features.uploads.adapters.heuristic_classifier import HeuristicImageClassifier
from app.features.uploads.adapters.sql_repository import SqlUploadsUnitOfWork
from app.features.uploads.domain import UPLOAD_ID_RE, Upload
from app.features.uploads.service import UploadService
from app.features.uploads.validation import default_validators
from app.features.vector_jobs.adapters.exporters import default_registry
from app.features.vector_jobs.adapters.sketch2vector_cli import Sketch2VectorCli
from app.features.vector_jobs.domain import (
    ALL_FORMATS,
    SourceImage,
    SourceKind,
    SourceRef,
    VectorOptions,
)
from app.features.vector_jobs.runner import VectorJobRunner
from app.features.vector_jobs.service import VectorJobService
from app.shared.clock import SystemClock
from app.shared.config import Settings, get_settings
from app.shared.db.session import create_engine, create_session_factory
from app.shared.errors import NotFound
from app.shared.http.client_ip import client_ip_hash
from app.shared.http.rate_limit import RecordingRateLimiter
from app.shared.ids import RandomIds
from app.shared.limits.policy import Bucket, enforce, limits_from_settings
from app.shared.limits.redis_limiter import RedisRateLimiter
from app.shared.ports import Clock, RateLimiter
from app.shared.storage.client import create_s3_client
from app.shared.storage.local import LocalStorage
from app.shared.storage.r2 import R2Storage
from app.workers.config import QUEUE_AI, QUEUE_MAINTENANCE, QUEUE_VECTOR, create_celery

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

log = structlog.get_logger(__name__)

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
        signing_s3 = (
            create_s3_client(settings, endpoint_url=settings.r2_public_endpoint)
            if settings.r2_public_endpoint
            else None
        )
        return R2Storage(storage_s3, settings.r2_bucket, signing_s3), storage_s3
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


def get_app_config(request: Request) -> ConfigOut:
    settings: Settings = request.app.state.settings
    defaults = VectorOptions().to_params()
    sketch_defaults = SketchParams()
    return ConfigOut(
        vector_options=VectorOptionsConfigOut(
            defaults=VectorOptionDefaultsOut(**defaults),
            formats=[f.value for f in ALL_FORMATS],
        ),
        sketch_jobs=SketchJobsConfigOut(
            enabled=settings.ai_enabled,
            styles=[s.value for s in ALL_STYLES],
            default_styles=[s.value for s in sketch_defaults.styles],
            garment_types=[g.value for g in ALL_GARMENTS],
            default_garment_type=sketch_defaults.garment.value,
        ),
    )


def get_rate_limiter(request: Request) -> RateLimiter:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    return RecordingRateLimiter(
        RedisRateLimiter(resources.redis, limits_from_settings(settings), SystemClock())
    )


async def limit_reads(
    ip_hash: Annotated[str, Depends(client_ip_hash)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> None:
    await enforce(limiter, Bucket.READS, ip_hash)


def _make_budget(settings: Settings, redis: Redis) -> RedisAiBudget:
    return RedisAiBudget(
        redis,
        cap_usd=settings.ai_daily_budget_usd,
        cost_per_image_usd=settings.ai_cost_per_image_usd,
        clock=SystemClock(),
    )


def get_ai_budget(request: Request) -> AiBudget:
    resources: Resources = request.app.state.resources
    return _make_budget(request.app.state.settings, resources.redis)


def get_upload_service(
    request: Request, limiter: Annotated[RateLimiter, Depends(get_rate_limiter)]
) -> UploadService:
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
        limiter=limiter,
    )


async def _load_upload(
    uow_factory: Callable[[], SqlUploadsUnitOfWork], clock: Clock, upload_id: str
) -> Upload:
    if not UPLOAD_ID_RE.fullmatch(upload_id):
        raise NotFound("Upload not found")
    async with uow_factory() as uow:
        upload = await uow.uploads.get(upload_id)
    if upload is None or upload.is_expired(clock.now()):
        raise NotFound("Upload not found")
    return upload


class VectorSourceResolver:
    """Finds the stored image behind an upload or a sketch option (vector_jobs imports neither feature)."""

    def __init__(
        self,
        uploads_uow: Callable[[], SqlUploadsUnitOfWork],
        sketch_uow: Callable[[], SqlSketchUnitOfWork],
        clock: Clock,
    ) -> None:
        self._uploads_uow = uploads_uow
        self._sketch_uow = sketch_uow
        self._clock = clock

    async def resolve(self, source: SourceRef) -> SourceImage:
        if source.kind is SourceKind.UPLOAD:
            upload = await _load_upload(self._uploads_uow, self._clock, source.id)
            return SourceImage(upload_id=upload.id, storage_key=upload.storage_key)
        if not OPTION_ID_RE.fullmatch(source.id):
            raise NotFound("Sketch option not found")
        async with self._sketch_uow() as uow:
            option = await uow.options.get(source.id)
            job = await uow.jobs.get(option.job_id) if option is not None else None
        if option is None or job is None or job.is_expired(self._clock.now()):
            raise NotFound("Sketch option not found")
        return SourceImage(
            upload_id=job.upload_id, storage_key=option.storage_key, sketch_option_id=option.id
        )


class PhotoSourceResolver:
    """Finds the stored photo behind an upload id for the sketch-jobs feature."""

    def __init__(self, uploads_uow: Callable[[], SqlUploadsUnitOfWork], clock: Clock) -> None:
        self._uploads_uow = uploads_uow
        self._clock = clock

    async def resolve(self, upload_id: str) -> PhotoSource:
        upload = await _load_upload(self._uploads_uow, self._clock, upload_id)
        return PhotoSource(upload_id=upload.id, storage_key=upload.storage_key)


def _vector_resolver(session_factory: async_sessionmaker[AsyncSession], clock: Clock) -> VectorSourceResolver:
    return VectorSourceResolver(
        partial(SqlUploadsUnitOfWork, session_factory), partial(SqlSketchUnitOfWork, session_factory), clock
    )


def get_vector_job_service(
    request: Request, limiter: Annotated[RateLimiter, Depends(get_rate_limiter)]
) -> VectorJobService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    clock = SystemClock()
    return VectorJobService(
        uow=partial(SqlJobsUnitOfWork, resources.session_factory),
        resolver=_vector_resolver(resources.session_factory, clock),
        queue=CeleryJobQueue(resources.celery),
        ids=RandomIds(),
        clock=clock,
        ttl=timedelta(hours=settings.file_ttl_hours),
        limiter=limiter,
    )


def get_sketch_job_service(
    request: Request,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    budget: Annotated[AiBudget, Depends(get_ai_budget)],
) -> SketchJobService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    clock = SystemClock()
    return SketchJobService(
        uow=partial(SqlSketchUnitOfWork, resources.session_factory),
        photos=PhotoSourceResolver(partial(SqlUploadsUnitOfWork, resources.session_factory), clock),
        queue=CeleryJobQueue(resources.celery),
        ids=RandomIds(),
        clock=clock,
        ttl=timedelta(hours=settings.file_ttl_hours),
        ai_enabled=settings.ai_enabled,
        limiter=limiter,
        budget=budget,
    )


def get_sketch_option_service(request: Request) -> SketchOptionQueryService:
    resources: Resources = request.app.state.resources
    return SketchOptionQueryService(
        uow=partial(SqlSketchUnitOfWork, resources.session_factory),
        signer=resources.storage,
        clock=SystemClock(),
    )


def get_job_query_service(request: Request) -> JobQueryService:
    resources: Resources = request.app.state.resources
    return JobQueryService(
        uow=partial(SqlJobsUnitOfWork, resources.session_factory),
        signer=resources.storage,
        clock=SystemClock(),
    )


def _stop_notifier(settings: Settings, redis: Redis) -> JobStopNotifier:
    return JobStopNotifier(
        RedisCancelFlags(redis),
        RedisProgressBus(redis),
        [SketchBudgetRelease(_make_budget(settings, redis)), JobStoppedMetrics(PrometheusJobMetrics())],
    )


def get_job_cancel_service(request: Request) -> JobCancelService:
    resources: Resources = request.app.state.resources
    settings: Settings = request.app.state.settings
    return JobCancelService(
        uow=partial(SqlJobsUnitOfWork, resources.session_factory),
        queue=CeleryJobQueue(resources.celery),
        notifier=_stop_notifier(settings, resources.redis),
        clock=SystemClock(),
    )


def get_job_events_service(request: Request) -> JobEventsService:
    resources: Resources = request.app.state.resources
    return JobEventsService(
        queries=get_job_query_service(request),
        bus=RedisProgressBus(resources.redis),
        heartbeat_s=SSE_HEARTBEAT_S,
    )


@asynccontextmanager
async def _worker_scope(
    settings: Settings,
) -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], R2Storage | LocalStorage, Redis]]:
    """One worker task. A fresh engine per task: no pooled connection crosses a fork or an event loop."""
    engine = create_engine(settings, null_pool=True)
    storage, storage_s3 = _build_storage(settings)
    redis = Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=2)
    try:
        yield create_session_factory(engine), storage, redis
    finally:
        await redis.aclose()
        await engine.dispose()
        if storage_s3 is not None:
            storage_s3.close()


async def run_vector_job(job_id: str) -> None:
    settings = get_settings()
    async with _worker_scope(settings) as (session_factory, storage, redis):
        runner = VectorJobRunner(
            uow=partial(SqlJobsUnitOfWork, session_factory),
            clock=(clock := SystemClock()),
            bus=RedisProgressBus(redis),
            resolver=_vector_resolver(session_factory, clock),
            storage=storage,
            vectorizer=Sketch2VectorCli(settings.vectorizer_script),
            exporters=default_registry(),
            flags=RedisCancelFlags(redis),
            metrics=PrometheusJobMetrics(),
        )
        await runner.run(job_id)


def build_sketch_generator(settings: Settings) -> tuple[SketchGenerator, float]:
    """Gemini when a key is set, otherwise the built-in fake (free, no network)."""
    if settings.gemini_api_key is not None:
        generator = GeminiSketchGenerator.from_api_key(
            settings.gemini_api_key.get_secret_value(), settings.gemini_model
        )
        return generator, settings.ai_cost_per_image_usd
    log.warning("sketch_generator_fake")
    return FakeSketchGenerator(), 0.0


def _sketch_runner(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    storage: R2Storage | LocalStorage,
    redis: Redis,
    generator: SketchGenerator,
    cost_per_image_usd: float,
) -> SketchJobRunner:
    return SketchJobRunner(
        uow=partial(SqlSketchUnitOfWork, session_factory),
        clock=(clock := SystemClock()),
        bus=RedisProgressBus(redis),
        photos=PhotoSourceResolver(partial(SqlUploadsUnitOfWork, session_factory), clock),
        storage=storage,
        generator=MeteredSketchGenerator(generator),
        prompts=PromptBuilder(),
        ids=RandomIds(),
        cost_per_image_usd=cost_per_image_usd,
        budget=_make_budget(settings, redis),
        metrics=PrometheusJobMetrics(),
    )


async def _close_generator(generator: SketchGenerator) -> None:
    close = getattr(generator, "aclose", None)  # the Gemini adapter closes the SDK's HTTP client
    if close is not None:
        with contextlib.suppress(Exception):
            await close()


async def start_sketch_job(job_id: str) -> list[str] | None:
    settings = get_settings()
    async with _worker_scope(settings) as (session_factory, storage, redis):
        # `start` never calls the generator, so a throwaway fake keeps this step free of the SDK.
        runner = _sketch_runner(settings, session_factory, storage, redis, FakeSketchGenerator(), 0.0)
        styles = await runner.start(job_id)
    return None if styles is None else [s.value for s in styles]


async def run_sketch_style(job_id: str, style: str, *, attempt: int, final: bool) -> dict[str, Any]:
    try:
        sketch_style = SketchStyle(style)
    except ValueError:
        return {
            "style": style,
            "ok": False,
            "option_id": None,
            "error": "internal_error",
            "calls": 0,
            "retry": False,
        }
    settings = get_settings()
    generator, cost = build_sketch_generator(settings)
    try:
        async with _worker_scope(settings) as (session_factory, storage, redis):
            runner = _sketch_runner(settings, session_factory, storage, redis, generator, cost)
            outcome = await runner.generate(job_id, sketch_style, attempt=attempt, final=final)
        return outcome.to_dict()
    finally:
        await _close_generator(generator)


async def finalize_sketch_job(job_id: str, results: list[Any]) -> None:
    settings = get_settings()
    generator, cost = build_sketch_generator(settings)  # finalize never calls it; only the price matters
    try:
        async with _worker_scope(settings) as (session_factory, storage, redis):
            runner = _sketch_runner(settings, session_factory, storage, redis, generator, cost)
            await runner.finalize(job_id, results)
    finally:
        await _close_generator(generator)


async def rollup_ai_usage() -> list[str]:
    settings = get_settings()
    async with _worker_scope(settings) as (session_factory, _storage, redis):
        rollup = AiUsageRollup(
            _make_budget(settings, redis), SqlAiUsageRepository(session_factory), SystemClock()
        )
        days = await rollup.run()
    return [d.isoformat() for d in days]


async def sweep_stuck_jobs() -> list[str]:
    settings = get_settings()
    async with _worker_scope(settings) as (session_factory, _storage, redis):
        sweeper = StuckJobSweeper(
            partial(SqlJobsUnitOfWork, session_factory), _stop_notifier(settings, redis), SystemClock()
        )
        return await sweeper.run()


async def cleanup_expired() -> dict[str, int]:
    settings = get_settings()
    async with _worker_scope(settings) as (session_factory, storage, _redis):
        cleaner = RetentionCleaner(partial(SqlRetentionUnitOfWork, session_factory), storage, SystemClock())
        return dataclasses.asdict(await cleaner.run())


def build_scrape_registry(settings: Settings, *, with_gauges: bool) -> CollectorRegistry:
    """Registry behind one internal /metrics port: every process's counters merged (multiprocess mode).

    ``with_gauges`` adds the values read from Redis at scrape time (AI budget, queue lengths); only the
    API's server sets it, so those series come from one target.
    """
    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
    if with_gauges:
        redis = SyncRedis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=2)
        registry.register(AiBudgetCollector(redis, cap_usd=settings.ai_daily_budget_usd, clock=SystemClock()))
        registry.register(QueueLengthCollector(redis, [QUEUE_AI, QUEUE_VECTOR, QUEUE_MAINTENANCE]))
    return registry


def init_metric_series() -> None:
    """Zero-initialise the labelled counters in this process (see the adapters' init_series)."""
    init_job_series()
    init_generator_series()
