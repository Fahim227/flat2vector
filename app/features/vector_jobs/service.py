from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

import structlog

from app.features.jobs.domain import Job, JobType, request_fingerprint
from app.features.jobs.ports import DuplicateIdempotencyKey, JobQueue, JobsUnitOfWork
from app.features.vector_jobs.domain import SourceRef, VectorOptions
from app.features.vector_jobs.ports import SourceImageResolver
from app.shared.limits.policy import Bucket, enforce
from app.shared.ports import Clock, IdFactory, RateLimiter

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class CreateVectorJob:
    source: SourceRef
    client_ip_hash: str
    options: VectorOptions = field(default_factory=VectorOptions)
    idempotency_key: str | None = None
    client_id_hash: str | None = None


class VectorJobService:
    def __init__(
        self,
        uow: Callable[[], JobsUnitOfWork],
        resolver: SourceImageResolver,
        queue: JobQueue,
        ids: IdFactory,
        clock: Clock,
        ttl: timedelta,
        limiter: RateLimiter,
    ) -> None:
        self._uow = uow
        self._resolver = resolver
        self._queue = queue
        self._ids = ids
        self._clock = clock
        self._ttl = ttl
        self._limiter = limiter

    async def _find_prior(self, client_ip_hash: str, key: str) -> Job | None:
        async with self._uow() as uow:
            return await uow.jobs.find_by_idempotency(client_ip_hash, key)

    async def create(self, cmd: CreateVectorJob) -> Job:
        request_hash = request_fingerprint(
            {"type": "vector", "source": cmd.source.to_params(), "options": cmd.options.to_params()}
        )
        if cmd.idempotency_key is not None:
            prior = await self._find_prior(cmd.client_ip_hash, cmd.idempotency_key)
            if prior is not None:
                prior.ensure_replay_of(request_hash, now=self._clock.now())
                log.info("idempotent_replay", job_id=prior.id)
                return prior
        await enforce(self._limiter, Bucket.VECTOR_JOBS, cmd.client_ip_hash)
        source = await self._resolver.resolve(cmd.source)
        job = Job.new(
            id=self._ids.new("job"),
            type=JobType.VECTOR,
            upload_id=source.upload_id,
            params={"source": cmd.source.to_params(), "options": cmd.options.to_params()},
            client_ip_hash=cmd.client_ip_hash,
            now=self._clock.now(),
            ttl=self._ttl,
            sketch_option_id=source.sketch_option_id,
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
            assert cmd.idempotency_key is not None
            prior = await self._find_prior(cmd.client_ip_hash, cmd.idempotency_key)
            if prior is None:
                raise
            prior.ensure_replay_of(request_hash, now=self._clock.now())
            log.info("idempotent_replay", job_id=prior.id)
            return prior
        return job
