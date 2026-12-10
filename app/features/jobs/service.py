from collections.abc import Callable

from app.features.jobs.domain import JOB_ID_RE, Job
from app.features.jobs.ports import JobsUnitOfWork
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import InvalidState, NotFound
from app.shared.ports import Clock, UrlSigner


class JobQueryService:
    def __init__(self, uow: Callable[[], JobsUnitOfWork], signer: UrlSigner, clock: Clock) -> None:
        self._uow = uow
        self._signer = signer
        self._clock = clock

    async def get(self, job_id: str) -> Job:
        if not JOB_ID_RE.fullmatch(job_id):
            raise NotFound("Job not found")
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id)
        if job is None or job.is_expired(self._clock.now()):
            raise NotFound("Job not found")
        return job

    async def file_url(self, job_id: str, fmt: str) -> str:
        job = await self.get(job_id)
        if job.status is not JobStatus.SUCCEEDED:
            raise InvalidState("Files are available once the job has succeeded.")
        files = (job.result or {}).get("files", {})
        key = files.get(fmt)
        if key is None:
            raise NotFound("File not found")
        return self._signer.signed_url(key, download_name=f"{job.id}.{fmt}")
