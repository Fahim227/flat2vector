from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, field_serializer

from app.features.jobs.domain import Job, ProgressEvent
from app.features.jobs.state_machine import JobStatus


class JobErrorOut(BaseModel):
    code: str
    detail: str


class JobResultOut(BaseModel):
    files: dict[str, str]


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class JobOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    events_url: str
    type: Literal["vector", "sketch"]
    status: Literal["queued", "running", "succeeded", "failed", "canceled"]
    stage: str | None
    progress: int
    created_at: datetime
    finished_at: datetime | None
    result: JobResultOut | None
    error: JobErrorOut | None

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return _iso(value)

    @field_serializer("finished_at")
    def _serialize_finished_at(self, value: datetime | None) -> str | None:
        return _iso(value) if value is not None else None

    @classmethod
    def from_domain(cls, job: Job) -> Self:
        result: JobResultOut | None = None
        if job.status is JobStatus.SUCCEEDED and job.result is not None:
            files = job.result.get("files", {})
            result = JobResultOut(files={fmt: f"/v1/jobs/{job.id}/files/{fmt}" for fmt in files})
        return cls(
            id=job.id,
            events_url=f"/v1/jobs/{job.id}/events",
            type=job.type.value,
            status=job.status.value,
            stage=job.stage,
            progress=job.progress,
            created_at=job.created_at,
            finished_at=job.finished_at,
            result=result,
            error=JobErrorOut(code=job.error.code, detail=job.error.detail) if job.error else None,
        )


class ProgressEventOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int
    type: Literal["progress", "completed", "failed", "canceled"]
    status: Literal["queued", "running", "succeeded", "failed", "canceled"]
    stage: str | None
    progress: int
    message: str | None
    job_url: str

    @classmethod
    def from_domain(cls, job_id: str, ev: ProgressEvent) -> Self:
        return cls(
            seq=ev.seq,
            type=ev.type.value,
            status=ev.status.value,
            stage=ev.stage,
            progress=ev.progress,
            message=ev.message,
            job_url=f"/v1/jobs/{job_id}",
        )
