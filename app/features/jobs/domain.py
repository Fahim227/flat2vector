import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Self

from app.features.jobs.state_machine import JobStatus, can_transition
from app.shared.errors import DomainError, InvalidState

JOB_ID_RE = re.compile(r"^job_[0-9A-Za-z]{22}$")
IDEMPOTENCY_KEY_PATTERN = r"^[\x21-\x7e]{1,64}$"
IDEMPOTENCY_DIFFERENT_REQUEST = (
    "This Idempotency-Key was already used with a different request. Use a new key."
)
IDEMPOTENCY_EXPIRED = "This Idempotency-Key belongs to a job that has expired. Use a new key."


CANCEL_NOT_ALLOWED = "Only a queued or running job can be canceled."

LIST_LIMIT_DEFAULT = 20
LIST_LIMIT_MAX = 100
INVALID_CURSOR = "The cursor is not valid. Start again without it."


class IdempotencyConflict(DomainError):
    code = "idempotency_conflict"
    title = "Idempotency key reused"
    status = 409


class InvalidCursor(DomainError):
    code = "invalid_cursor"
    title = "Invalid cursor"
    status = 400


def request_fingerprint(payload: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of a validated request (key order does not matter)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class JobType(StrEnum):
    VECTOR = "vector"
    SKETCH = "sketch"


# Longest a job may stay `running` before the stuck-job sweep (limit + margin) fails it.
# vector = the Celery hard time_limit; sketch = the whole chord
# (3 styles x up to 4 calls x 65 s with backoff, plus queueing).
RUN_HARD_LIMIT_S: Mapping[JobType, int] = MappingProxyType({JobType.VECTOR: 330, JobType.SKETCH: 600})


class JobCanceled(Exception):
    """Raised inside a runner when the job's stop flag is set.

    Never a DomainError: it must not fail the job.
    """

    def __init__(self, job_id: str) -> None:
        super().__init__(f"Job {job_id} was canceled")
        self.job_id = job_id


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
    request_hash: str | None = None
    client_id_hash: str | None = None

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
        idempotency_key: str | None = None,
        request_hash: str | None = None,
        client_id_hash: str | None = None,
    ) -> Self:
        if (idempotency_key is None) != (request_hash is None):
            raise ValueError("idempotency_key and request_hash must be given together")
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
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            client_id_hash=client_id_hash,
        )

    def ensure_replay_of(self, request_hash: str, *, now: datetime) -> None:
        """Raise IdempotencyConflict unless this job is a live job created by the same request."""
        if self.request_hash != request_hash:
            raise IdempotencyConflict(IDEMPOTENCY_DIFFERENT_REQUEST)
        if self.is_expired(now):
            raise IdempotencyConflict(IDEMPOTENCY_EXPIRED)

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


@dataclass(frozen=True)
class JobCursor:
    created_at: datetime  # aware UTC, whole seconds
    id: str

    def encode(self) -> str:
        raw = f"{int(self.created_at.timestamp())}:{self.id}"
        return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()

    @classmethod
    def decode(cls, raw: str) -> Self:
        try:
            text = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("ascii")
            epoch_s, sep, job_id = text.partition(":")
            if not sep or not epoch_s.isascii() or not epoch_s.isdigit() or not JOB_ID_RE.fullmatch(job_id):
                raise ValueError("malformed cursor")
            created_at = datetime.fromtimestamp(int(epoch_s), tz=UTC)
        except (ValueError, binascii.Error, OverflowError, OSError) as exc:
            raise InvalidCursor(INVALID_CURSOR) from exc
        return cls(created_at=created_at, id=job_id)


@dataclass(frozen=True)
class JobListQuery:
    """Exactly one scope: one client (client_id_hash) or every owner (all_owners, the admin view)."""

    client_id_hash: str | None
    now: datetime
    limit: int  # rows to return (the repository is asked for limit + 1)
    statuses: frozenset[JobStatus] | None = None
    type: JobType | None = None
    created_after: datetime | None = None  # inclusive
    created_before: datetime | None = None  # exclusive
    after: JobCursor | None = None
    all_owners: bool = False

    def __post_init__(self) -> None:
        if self.all_owners == (self.client_id_hash is not None):
            raise ValueError("a job list is scoped to a client_id_hash or to all_owners, not both or neither")


@dataclass(frozen=True)
class JobPage:
    items: list[Job]
    next_cursor: str | None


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
