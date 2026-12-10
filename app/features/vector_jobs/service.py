from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from app.features.jobs.domain import Job, JobType
from app.features.jobs.ports import JobQueue, JobsUnitOfWork
from app.features.vector_jobs.domain import VectorOptions
from app.features.vector_jobs.ports import SourceImageResolver
from app.shared.ports import Clock, IdFactory


@dataclass(frozen=True)
class CreateVectorJob:
    upload_id: str
    client_ip_hash: str
    options: VectorOptions = field(default_factory=VectorOptions)


class VectorJobService:
    def __init__(
        self,
        uow: Callable[[], JobsUnitOfWork],
        resolver: SourceImageResolver,
        queue: JobQueue,
        ids: IdFactory,
        clock: Clock,
        ttl: timedelta,
    ) -> None:
        self._uow = uow
        self._resolver = resolver
        self._queue = queue
        self._ids = ids
        self._clock = clock
        self._ttl = ttl

    async def create(self, cmd: CreateVectorJob) -> Job:
        source = await self._resolver.resolve(cmd.upload_id)
        job = Job.new(
            id=self._ids.new("job"),
            type=JobType.VECTOR,
            upload_id=source.upload_id,
            params={
                "source": {"type": "upload", "upload_id": source.upload_id},
                "options": cmd.options.to_params(),
            },
            client_ip_hash=cmd.client_ip_hash,
            now=self._clock.now(),
            ttl=self._ttl,
        )
        async with self._uow() as uow:
            await uow.jobs.add(job)
            # Known limitation until B7: if enqueueing fails after the commit (Redis down), the
            # request fails with a 500 and the job stays queued.
            uow.after_commit(lambda: self._queue.enqueue(job))
            await uow.commit()
        return job
