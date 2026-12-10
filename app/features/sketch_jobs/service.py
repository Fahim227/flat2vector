from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from app.features.jobs.domain import Job, JobType
from app.features.jobs.ports import JobQueue
from app.features.sketch_jobs.domain import OPTION_ID_RE, AiDisabled, SketchOption, SketchParams
from app.features.sketch_jobs.ports import PhotoResolver, SketchUnitOfWork
from app.shared.errors import NotFound
from app.shared.ports import Clock, IdFactory, UrlSigner


@dataclass(frozen=True)
class CreateSketchJob:
    upload_id: str
    client_ip_hash: str
    params: SketchParams = field(default_factory=SketchParams)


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
    ) -> None:
        self._uow = uow
        self._photos = photos
        self._queue = queue
        self._ids = ids
        self._clock = clock
        self._ttl = ttl
        self._ai_enabled = ai_enabled

    async def create(self, cmd: CreateSketchJob) -> Job:
        if not self._ai_enabled:
            raise AiDisabled("AI sketch generation is turned off on this server.")
        photo = await self._photos.resolve(cmd.upload_id)
        job = Job.new(
            id=self._ids.new("job"),
            type=JobType.SKETCH,
            upload_id=photo.upload_id,
            params=cmd.params.to_params(),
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
