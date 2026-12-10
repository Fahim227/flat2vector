from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

import structlog

from app.features.jobs.domain import Job, JobError
from app.features.jobs.ports import JobsUnitOfWork, ProgressCallback
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import DomainError
from app.shared.ports import Clock

log = structlog.get_logger(__name__)

MAX_ATTEMPTS = 2


class JobRunner(ABC):
    def __init__(self, uow: Callable[[], JobsUnitOfWork], clock: Clock) -> None:
        self._uow = uow
        self._clock = clock

    @abstractmethod
    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        """Do the work and return the job result. Raise a DomainError to fail the job."""

    def _progress(self, job: Job) -> ProgressCallback:
        def callback(stage: str, percent: int) -> None:
            log.info("job_progress", stage=stage, percent=percent)

        return callback

    async def run(self, job_id: str) -> None:
        with structlog.contextvars.bound_contextvars(job_id=job_id):
            job = await self._start(job_id)
            if job is None:
                return
            error: JobError | None = None
            result: dict[str, Any] = {}
            try:
                result = await self.execute(job, self._progress(job))
            except DomainError as exc:
                error = JobError(exc.code, exc.message)
            except Exception:
                log.exception("job_failed_unexpectedly")
                error = JobError("internal_error", "Unexpected error while processing the job.")
            await self._finish(job_id, result, error)

    async def _start(self, job_id: str) -> Job | None:
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None:
                log.warning("job_missing")
                return None
            if job.status.is_terminal:
                log.info("job_already_terminal", status=job.status.value)
                return None
            now = self._clock.now()
            if job.status is JobStatus.RUNNING:  # redelivered after a worker loss
                if job.attempts >= MAX_ATTEMPTS:
                    job.fail(
                        JobError("worker_lost", "The worker stopped while processing this job."), now=now
                    )
                    await uow.jobs.save(job)
                    await uow.commit()
                    return None
                job.transition_to(JobStatus.QUEUED, now=now)
            job.transition_to(JobStatus.RUNNING, now=now)
            job.report("preparing", 0)
            await uow.jobs.save(job)
            await uow.commit()
            return job

    async def _finish(self, job_id: str, result: dict[str, Any], error: JobError | None) -> None:
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None or job.status.is_terminal:
                log.info("job_finish_skipped", status=job.status.value if job else None)
                return
            now = self._clock.now()
            if error is not None:
                job.fail(error, now=now)
            else:
                job.succeed(result, now=now)
            await uow.jobs.save(job)
            await uow.commit()
