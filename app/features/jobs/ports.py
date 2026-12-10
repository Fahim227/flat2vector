from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from app.features.jobs.domain import Job, ProgressEvent
from app.shared.ports import UnitOfWork

ProgressCallback = Callable[[str, int], None]


class JobRepository(Protocol):
    async def add(self, job: Job) -> None: ...

    async def get(self, job_id: str, *, for_update: bool = False) -> Job | None: ...

    async def save(self, job: Job) -> None: ...


class JobsUnitOfWork(UnitOfWork, Protocol):
    @property
    def jobs(self) -> JobRepository: ...


class JobQueue(Protocol):
    def enqueue(self, job: Job) -> None:
        """Hand the job to the worker. Sync; call it after the commit."""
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
