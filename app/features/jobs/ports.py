from collections.abc import Callable
from typing import Protocol

from app.features.jobs.domain import Job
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
