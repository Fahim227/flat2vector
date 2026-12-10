from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, field_serializer

from app.features.jobs.domain import Job, ProgressEvent
from app.features.jobs.state_machine import JobStatus


class JobErrorOut(BaseModel):
    code: str
    detail: str


class LayerOut(BaseModel):
    name: str
    paths: int


class AccuracyOut(BaseModel):
    line_f1: float


class JobResultOut(BaseModel):
    files: dict[str, str]
    garments: int | None
    layers: list[LayerOut] | None
    accuracy: AccuracyOut | None


# Postgres JSONB does not keep object key order, so the API restores the canonical order itself.
# Same values as vector_jobs ExportFormat (the jobs core cannot import it).
_FILE_ORDER = ("svg", "pdf", "eps", "png", "zip")


def _ordered_files(files: dict[str, str]) -> list[str]:
    known = [f for f in _FILE_ORDER if f in files]
    return known + sorted(f for f in files if f not in _FILE_ORDER)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _garments(raw: object) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _layers(raw: object) -> list[LayerOut] | None:
    """Rows stored before B4 kept ``layers`` as a dict; those (and anything odd) render as null."""
    if not isinstance(raw, list):
        return None
    layers: list[LayerOut] = []
    for item in raw:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not _is_int(item.get("paths"))
        ):
            return None
        layers.append(LayerOut(name=item["name"], paths=item["paths"]))
    return layers


def _accuracy(raw: object) -> AccuracyOut | None:
    if not isinstance(raw, dict):
        return None
    value = raw.get("line_f1")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return AccuracyOut(line_f1=float(value))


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
            result = JobResultOut(
                files={fmt: f"/v1/jobs/{job.id}/files/{fmt}" for fmt in _ordered_files(files)},
                garments=_garments(job.result.get("garments")),
                layers=_layers(job.result.get("layers")),
                accuracy=_accuracy(job.result.get("accuracy")),
            )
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
