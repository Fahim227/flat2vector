from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, ClassVar

import structlog

from app.features.jobs.domain import Job, JobError, ProgressEvent
from app.features.jobs.ports import JobsUnitOfWork, ProgressBus, ProgressCallback
from app.features.jobs.progress import ProgressReporter
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import DomainError
from app.shared.ports import Clock

log = structlog.get_logger(__name__)

MAX_ATTEMPTS = 2


class JobRunner(ABC):
    stage_messages: ClassVar[Mapping[str, str]] = {"preparing": "Preparing"}

    def __init__(
        self,
        uow: Callable[[], JobsUnitOfWork],
        clock: Clock,
        bus: ProgressBus,
        *,
        publish_interval_s: float = 0.25,
        save_interval_s: float = 1.0,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._bus = bus
        self._publish_interval_s = publish_interval_s
        self._save_interval_s = save_interval_s

    @abstractmethod
    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        """Do the work and return the job result. Raise a DomainError to fail the job."""

    async def _publish(self, job_id: str, event: ProgressEvent) -> None:
        try:
            await self._bus.publish(job_id, event)
        except Exception:
            log.warning("progress_publish_failed", exc_info=True)

    async def run(self, job_id: str) -> None:
        with structlog.contextvars.bound_contextvars(job_id=job_id):
            job = await self._start(job_id)
            if job is None:
                return
            reporter = ProgressReporter(
                job,
                bus=self._bus,
                uow=self._uow,
                messages=self.stage_messages,
                publish_interval_s=self._publish_interval_s,
                save_interval_s=self._save_interval_s,
            )
            reporter.start()
            error: JobError | None = None
            result: dict[str, Any] = {}
            try:
                result = await self.execute(job, reporter.callback)
            except DomainError as exc:
                error = JobError(exc.code, exc.message)
            except Exception:
                log.exception("job_failed_unexpectedly")
                error = JobError("internal_error", "Unexpected error while processing the job.")
            finally:
                await reporter.close()
            final = await self._finish(job_id, result, error, reporter.reached)
            if final is not None:
                await self._publish(job_id, ProgressEvent.from_job(final))

    async def _start(self, job_id: str) -> Job | None:
        lost: Job | None = None
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None:
                log.warning("job_missing")
                return None
            if job.status.is_terminal:
                log.info("job_already_terminal", status=job.status.value)
                return None
            now = self._clock.now()
            if job.status is JobStatus.RUNNING and job.attempts >= MAX_ATTEMPTS:  # redelivered, too often
                job.fail(JobError("worker_lost", "The worker stopped while processing this job."), now=now)
                await uow.jobs.save(job)
                await uow.commit()
                lost = job
            else:
                if job.status is JobStatus.RUNNING:  # redelivered after a worker loss
                    job.transition_to(JobStatus.QUEUED, now=now)
                job.transition_to(JobStatus.RUNNING, now=now)
                job.report("preparing", 0)
                await uow.jobs.save(job)
                await uow.commit()
                return job
        await self._publish(lost.id, ProgressEvent.from_job(lost))
        return None

    async def _finish(
        self,
        job_id: str,
        result: dict[str, Any],
        error: JobError | None,
        reached: tuple[str | None, int] = (None, 0),
    ) -> Job | None:
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None or job.status.is_terminal:
                log.info("job_finish_skipped", status=job.status.value if job else None)
                return None
            now = self._clock.now()
            if error is not None:
                if reached[0] is not None:  # progress saves are throttled: keep what was reached
                    job.report(reached[0], reached[1])
                job.fail(error, now=now)
            else:
                job.succeed(result, now=now)
            await uow.jobs.save(job)
            await uow.commit()
            return job
