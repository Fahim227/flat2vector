from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

import structlog

from app.features.jobs.domain import Job, JobType, request_fingerprint
from app.features.jobs.ports import DuplicateIdempotencyKey, JobQueue
from app.features.sketch_jobs.domain import (
    OPTION_ID_RE,
    AiDisabled,
    BudgetReservation,
    SketchOption,
    SketchParams,
)
from app.features.sketch_jobs.ports import AiBudget, PhotoResolver, SketchUnitOfWork
from app.shared.errors import NotFound
from app.shared.limits.policy import Bucket, enforce
from app.shared.ports import Clock, IdFactory, RateLimiter, UrlSigner

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class CreateSketchJob:
    upload_id: str
    client_ip_hash: str
    params: SketchParams = field(default_factory=SketchParams)
    idempotency_key: str | None = None
    client_id_hash: str | None = None


class SketchJobService:
    def __init__(
        self,
        uow: Callable[[], SketchUnitOfWork],
        photos: PhotoResolver,
        queue: JobQueue,
        ids: IdFactory,
        clock: Clock,
        ttl: timedelta,
        ai_enabled: bool,
        limiter: RateLimiter,
        budget: AiBudget,
    ) -> None:
        self._uow = uow
        self._photos = photos
        self._queue = queue
        self._ids = ids
        self._clock = clock
        self._ttl = ttl
        self._ai_enabled = ai_enabled
        self._limiter = limiter
        self._budget = budget

    async def _find_prior(self, client_ip_hash: str, key: str) -> Job | None:
        async with self._uow() as uow:
            return await uow.jobs.find_by_idempotency(client_ip_hash, key)

    async def _release(self, reservation: BudgetReservation) -> None:
        try:
            await self._budget.settle(reservation, images=0, calls=0)
        except Exception:
            log.error("ai_budget_release_failed", job_id=reservation.job_id, exc_info=True)

    async def create(self, cmd: CreateSketchJob) -> Job:
        if not self._ai_enabled:
            raise AiDisabled("AI sketch generation is turned off on this server.")
        request_hash = request_fingerprint(
            {
                "type": "sketch",
                "upload_id": cmd.upload_id,
                "garment_type": cmd.params.garment.value,
                "styles": [s.value for s in cmd.params.styles],
            }
        )
        if cmd.idempotency_key is not None:
            prior = await self._find_prior(cmd.client_ip_hash, cmd.idempotency_key)
            if prior is not None:
                prior.ensure_replay_of(request_hash, now=self._clock.now())
                log.info("idempotent_replay", job_id=prior.id)
                return prior
        await enforce(self._limiter, Bucket.SKETCH_JOBS, cmd.client_ip_hash)
        photo = await self._photos.resolve(cmd.upload_id)
        job_id = self._ids.new("job")
        reservation = await self._budget.reserve(job_id, len(cmd.params.styles))
        job = Job.new(
            id=job_id,
            type=JobType.SKETCH,
            upload_id=photo.upload_id,
            params={**cmd.params.to_params(), "budget": reservation.to_params()},
            client_ip_hash=cmd.client_ip_hash,
            now=self._clock.now(),
            ttl=self._ttl,
            idempotency_key=cmd.idempotency_key,
            request_hash=request_hash if cmd.idempotency_key is not None else None,
            client_id_hash=cmd.client_id_hash,
        )
        try:
            async with self._uow() as uow:
                await uow.jobs.add(job)
                # Known limitation until B7: if enqueueing fails after the commit (Redis down), the
                # request fails with a 500 and the job stays queued.
                uow.after_commit(lambda: self._queue.enqueue(job))
                await uow.commit()
        except DuplicateIdempotencyKey:
            await self._release(reservation)
            assert cmd.idempotency_key is not None
            prior = await self._find_prior(cmd.client_ip_hash, cmd.idempotency_key)
            if prior is None:
                raise
            prior.ensure_replay_of(request_hash, now=self._clock.now())
            log.info("idempotent_replay", job_id=prior.id)
            return prior
        return job


class SketchOptionQueryService:
    def __init__(self, uow: Callable[[], SketchUnitOfWork], signer: UrlSigner, clock: Clock) -> None:
        self._uow = uow
        self._signer = signer
        self._clock = clock

    async def get(self, option_id: str) -> tuple[SketchOption, str]:
        if not OPTION_ID_RE.fullmatch(option_id):
            raise NotFound("Sketch option not found")
        async with self._uow() as uow:
            option = await uow.options.get(option_id)
            job = await uow.jobs.get(option.job_id) if option is not None else None
        if option is None or job is None or job.is_expired(self._clock.now()):
            raise NotFound("Sketch option not found")
        return option, self._signer.signed_url(option.storage_key)
