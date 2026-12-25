from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol

from app.features.jobs.domain import Job, JobListQuery, JobType, ProgressEvent
from app.shared.ports import UnitOfWork

ProgressCallback = Callable[[str, int], None]


class DuplicateIdempotencyKey(Exception):
    """Raised by JobsUnitOfWork.commit when (client_ip_hash, idempotency_key) already exists.

    Nothing was written and no after-commit callback ran.
    """


class JobRepository(Protocol):
    async def add(self, job: Job) -> None: ...

    async def get(self, job_id: str, *, for_update: bool = False) -> Job | None: ...

    async def save(self, job: Job) -> None: ...

    async def find_by_idempotency(self, client_ip_hash: str, key: str) -> Job | None: ...

    async def list_jobs(self, query: JobListQuery, fetch: int) -> list[Job]:
        """Jobs with client_id_hash == query.client_id_hash (any owner, unowned included, when
        query.all_owners), expires_at > query.now and the query's filters, ordered created_at DESC,
        id DESC, after query.after if set; at most `fetch` rows."""
        ...

    async def lock_running_started_before(self, job_type: JobType, cutoff: datetime, limit: int) -> list[Job]:
        """Running jobs of job_type with started_at < cutoff, oldest first, locked.

        Rows locked elsewhere are skipped.
        """
        ...


class JobsUnitOfWork(UnitOfWork, Protocol):
    @property
    def jobs(self) -> JobRepository: ...


class JobQueue(Protocol):
    def enqueue(self, job: Job) -> None:
        """Hand the job to the worker. Sync; call it after the commit."""
        ...

    def revoke(self, job: Job) -> None:
        """Best effort: tell workers to drop the job's queued task. Sync; may raise (callers log)."""
        ...


class CancelFlags(Protocol):
    async def set(self, job_id: str) -> None:
        """Mark the job as 'stop now'. Never raises (logs instead)."""
        ...

    async def is_set(self, job_id: str) -> bool:
        """False when unset or when the store is down (logged). Never raises."""
        ...


class JobStoppedHook(Protocol):
    async def job_stopped(self, job: Job, *, was_running: bool) -> None:
        """Called after a cancel or sweep committed a terminal status for job.

        May raise; callers log and continue.
        """
        ...


class ProgressBusUnavailable(Exception):
    """Redis (or the bus backend) failed. Never a DomainError: it must not reach HTTP or fail a job."""


class ProgressSubscription(Protocol):
    def events(self, heartbeat_s: float) -> AsyncIterator[ProgressEvent | None]:
        """Live events in publish order; None after heartbeat_s of silence. Raises ProgressBusUnavailable."""
        ...


class ProgressBus(Protocol):
    async def publish(self, job_id: str, event: ProgressEvent) -> ProgressEvent:
        """Assign the next seq, store as last (TTL 1 h), publish. Returns the event with its seq."""
        ...

    async def last(self, job_id: str) -> ProgressEvent | None: ...

    def subscribe(self, job_id: str) -> AbstractAsyncContextManager[ProgressSubscription]:
        """Entering returns once the subscription is confirmed. Exiting always releases the connection."""
        ...


class JobMetrics(Protocol):
    def job_finished(self, job: Job) -> None:
        """Count a job that just reached a terminal status. Sync, must not block; callers log failures."""
        ...
