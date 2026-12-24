from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, ClassVar

import structlog

from app.features.jobs.domain import Job, JobCanceled, JobError, ProgressEvent
from app.features.jobs.metrics import record_finished
from app.features.jobs.ports import CancelFlags, JobMetrics, JobsUnitOfWork, ProgressBus, ProgressCallback
from app.features.jobs.progress import ProgressReporter
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import CANCEL_POLL_S, CancelWatch, stopping_callback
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
        flags: CancelFlags,
        metrics: JobMetrics | None = None,
        cancel_poll_s: float = CANCEL_POLL_S,
        publish_interval_s: float = 0.25,
        save_interval_s: float = 1.0,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._bus = bus
        self._flags = flags
        self._metrics = metrics
        self._cancel_poll_s = cancel_poll_s
        self._publish_interval_s = publish_interval_s
        self._save_interval_s = save_interval_s

    @abstractmethod
    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        """Do the work and return the job result. Raise a DomainError to fail the job."""

    async def checkpoint(self, job: Job) -> None:
        """Raise JobCanceled when the job's stop flag is set. Call between the steps of execute."""
        if await self._flags.is_set(job.id):
            raise JobCanceled(job.id)

    async def discard(self, job: Job) -> None:
        """Delete what execute stored for this job (default: nothing)."""
        return None

    async def _discard_safely(self, job: Job) -> None:
        try:
            await self.discard(job)
        except Exception:
            log.error("job_discard_failed", exc_info=True)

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
            watch = CancelWatch(job_id, self._flags, poll_s=self._cancel_poll_s)
            watch.start()
            canceled = False
            error: JobError | None = None
            result: dict[str, Any] = {}
            unexpected: Exception | None = None
            try:
                result = await self.execute(job, stopping_callback(watch, reporter.callback))
            except JobCanceled:
                canceled = True
            except DomainError as exc:
                error = JobError(exc.code, exc.message)
            except Exception as exc:
                unexpected = exc
                error = JobError("internal_error", "Unexpected error while processing the job.")
            finally:
                await watch.close()
                await reporter.close()
            if error is not None:
                stage, progress = reporter.reached
                if unexpected is None:
                    log.error(
                        "job_failed", code=error.code, stage=stage, progress=progress, type=job.type.value
                    )
                else:
                    log.error(
                        "job_failed_unexpectedly",
                        code=error.code,
                        stage=stage,
                        progress=progress,
                        type=job.type.value,
                        exc_info=unexpected,
                    )
            if canceled:
                log.info("job_stopped_by_flag")
                await self._discard_safely(job)
                stopped = await self._acknowledge_stop(job_id)
                if stopped is not None:
                    record_finished(self._metrics, stopped)
                    await self._publish(job_id, ProgressEvent.from_job(stopped))
                return
            final, stored = await self._finish(job_id, result, error, reporter.reached)
            if final is not None:
                record_finished(self._metrics, final)
                await self._publish(job_id, ProgressEvent.from_job(final))
            elif stored in (JobStatus.CANCELED, JobStatus.FAILED):
                await self._discard_safely(job)

    async def _acknowledge_stop(self, job_id: str) -> Job | None:
        """The flag was seen but the job is not terminal (should not happen): cancel it now."""
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None or job.status.is_terminal:
                return None
            log.warning("cancel_flag_without_status")
            job.transition_to(JobStatus.CANCELED, now=self._clock.now())
            await uow.jobs.save(job)
            await uow.commit()
            return job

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
        record_finished(self._metrics, lost)
        await self._publish(lost.id, ProgressEvent.from_job(lost))
        return None

    async def _finish(
        self,
        job_id: str,
        result: dict[str, Any],
        error: JobError | None,
        reached: tuple[str | None, int] = (None, 0),
    ) -> tuple[Job | None, JobStatus | None]:
        """The saved job, or (None, the stored status or None) when the job was skipped."""
        async with self._uow() as uow:
            job = await uow.jobs.get(job_id, for_update=True)
            if job is None or job.status.is_terminal:
                log.info("job_finish_skipped", status=job.status.value if job else None)
                return None, job.status if job else None
            now = self._clock.now()
            if error is not None:
                if reached[0] is not None:  # progress saves are throttled: keep what was reached
                    job.report(reached[0], reached[1])
                job.fail(error, now=now)
            else:
                job.succeed(result, now=now)
            await uow.jobs.save(job)
            await uow.commit()
            return job, job.status
