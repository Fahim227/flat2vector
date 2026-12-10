import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Self

from app.features.jobs.state_machine import JobStatus, can_transition
from app.shared.errors import InvalidState

JOB_ID_RE = re.compile(r"^job_[0-9A-Za-z]{22}$")


class JobType(StrEnum):
    VECTOR = "vector"
    SKETCH = "sketch"


@dataclass(frozen=True)
class JobError:
    code: str
    detail: str


class InvalidJobTransition(InvalidState):
    def __init__(self, job_id: str, src: JobStatus, dst: JobStatus) -> None:
        super().__init__(f"Job {job_id} cannot go from {src.value} to {dst.value}")


@dataclass
class Job:
    id: str
    type: JobType
    status: JobStatus
    stage: str | None
    progress: int
    upload_id: str
    params: dict[str, Any]
    result: dict[str, Any] | None
    error: JobError | None
    attempts: int
    client_ip_hash: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    expires_at: datetime
    sketch_option_id: str | None = None
    idempotency_key: str | None = None

    @classmethod
    def new(
        cls,
        *,
        id: str,
        type: JobType,
        upload_id: str,
        params: dict[str, Any],
        client_ip_hash: str,
        now: datetime,
        ttl: timedelta,
        sketch_option_id: str | None = None,
    ) -> Self:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        created_at = now.replace(microsecond=0)
        return cls(
            id=id,
            type=type,
            status=JobStatus.QUEUED,
            stage=None,
            progress=0,
            upload_id=upload_id,
            params=params,
            result=None,
            error=None,
            attempts=0,
            client_ip_hash=client_ip_hash,
            created_at=created_at,
            started_at=None,
            finished_at=None,
            expires_at=created_at + ttl,
            sketch_option_id=sketch_option_id,
        )

    def transition_to(self, new: JobStatus, *, now: datetime) -> None:
        if not can_transition(self.status, new):
            raise InvalidJobTransition(self.id, self.status, new)
        self.status = new
        if new is JobStatus.RUNNING:
            self.started_at = now
            self.attempts += 1
        if new.is_terminal:
            self.finished_at = now

    def report(self, stage: str, progress: int) -> None:
        self.stage = stage
        self.progress = max(self.progress, min(progress, 100))

    def succeed(self, result: dict[str, Any], *, now: datetime) -> None:
        self.transition_to(JobStatus.SUCCEEDED, now=now)
        self.result = result
        self.report("done", 100)

    def fail(self, error: JobError, *, now: datetime) -> None:
        self.transition_to(JobStatus.FAILED, now=now)
        self.error = error

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at


class EventType(StrEnum):
    PROGRESS = "progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


_TERMINAL_EVENT_TYPES = {
    JobStatus.SUCCEEDED: EventType.COMPLETED,
    JobStatus.FAILED: EventType.FAILED,
    JobStatus.CANCELED: EventType.CANCELED,
}


@dataclass(frozen=True)
class ProgressEvent:
    seq: int  # 0 = not yet published / synthesized from the DB
    type: EventType
    status: JobStatus
    stage: str | None
    progress: int
    message: str | None

    @property
    def is_terminal(self) -> bool:
        return self.type is not EventType.PROGRESS

    @classmethod
    def from_job(cls, job: Job, *, message: str | None = None, seq: int = 0) -> Self:
        if message is None and job.status is JobStatus.FAILED and job.error is not None:
            message = job.error.detail
        return cls(
            seq=seq,
            type=_TERMINAL_EVENT_TYPES.get(job.status, EventType.PROGRESS),
            status=job.status,
            stage=job.stage,
            progress=job.progress,
            message=message,
        )
