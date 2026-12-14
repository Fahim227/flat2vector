from collections.abc import Callable

import structlog

from app.features.jobs.domain import Job, JobType
from app.features.jobs.ports import JobsUnitOfWork
from app.features.jobs.stopping import JobStopNotifier
from app.features.maintenance.domain import (
    CLEANUP_BATCH_SIZE,
    WORKER_TIMEOUT,
    CleanupReport,
    job_prefixes,
    stuck_cutoff,
    upload_prefix,
)
from app.features.maintenance.ports import RetentionUnitOfWork
from app.shared.ports import Clock, ObjectStorage

log = structlog.get_logger(__name__)


class StuckJobSweeper:
    """Fails `running` jobs that outlived their hard limit plus a margin (their worker died)."""

    def __init__(
        self,
        uow: Callable[[], JobsUnitOfWork],
        notifier: JobStopNotifier,
        clock: Clock,
        *,
        batch_size: int = CLEANUP_BATCH_SIZE,
    ) -> None:
        self._uow = uow
        self._notifier = notifier
        self._clock = clock
        self._batch_size = batch_size

    async def run(self) -> list[str]:
        now = self._clock.now()
        swept: list[str] = []
        while True:
            failed: list[Job] = []
            exhausted = True
            async with self._uow() as uow:
                for job_type in JobType:
                    jobs = await uow.jobs.lock_running_started_before(
                        job_type, stuck_cutoff(now, job_type), self._batch_size
                    )
                    if len(jobs) >= self._batch_size:
                        exhausted = False
                    for job in jobs:
                        job.fail(WORKER_TIMEOUT, now=now)
                        await uow.jobs.save(job)
                        failed.append(job)
                await uow.commit()
            for job in failed:
                log.warning("job_swept", job_id=job.id, type=job.type.value, started_at=job.started_at)
                await self._notifier.stopped(job, was_running=True)
                swept.append(job.id)
            if exhausted:
                break
        log.info("stuck_jobs_swept", count=len(swept))
        return swept


class RetentionCleaner:
    """Deletes expired jobs and uploads together with their stored files."""

    def __init__(
        self,
        uow: Callable[[], RetentionUnitOfWork],
        storage: ObjectStorage,
        clock: Clock,
        *,
        batch_size: int = CLEANUP_BATCH_SIZE,
    ) -> None:
        self._uow = uow
        self._storage = storage
        self._clock = clock
        self._batch_size = batch_size

    async def run(self) -> CleanupReport:
        now = self._clock.now()
        jobs = uploads = objects = 0
        while True:
            async with self._uow() as uow:
                ids = await uow.retention.delete_expired_jobs(now, self._batch_size)
                if not ids:
                    break
                objects += await self._delete_files([p for i in ids for p in job_prefixes(i)])
                await uow.commit()
            jobs += len(ids)
        while True:
            async with self._uow() as uow:
                ids = await uow.retention.delete_expired_uploads(now, self._batch_size)
                if not ids:
                    break
                objects += await self._delete_files([upload_prefix(i) for i in ids])
                await uow.commit()
            uploads += len(ids)
        report = CleanupReport(jobs=jobs, uploads=uploads, objects=objects)
        log.info("retention_cleanup_done", jobs=jobs, uploads=uploads, objects=objects)
        return report

    async def _delete_files(self, prefixes: list[str]) -> int:
        deleted = 0
        try:
            for prefix in prefixes:
                deleted += await self._storage.delete_prefix(prefix)
        except Exception:
            log.error("retention_storage_failed", exc_info=True)
            raise
        return deleted
