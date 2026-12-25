from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, field_serializer

from app.features.jobs.domain import Job, JobPage, JobType, ProgressEvent
from app.features.jobs.state_machine import JobStatus


class SketchOptionOut(BaseModel):
    id: str
    style: str
    image_url: str
    width: int
    height: int


class SketchResultOut(BaseModel):
    options: list[SketchOptionOut]
    failed_styles: list[str]


class JobErrorOut(BaseModel):
    code: str
    detail: str
    stage: str | None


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


def _sketch_result(raw: dict[str, Any], sign: Callable[[str], str] | None) -> SketchResultOut | None:
    """Stored sketch results (and anything odd) render as null; ``usage`` and storage keys never leave."""
    if sign is None:
        return None
    options = raw.get("options")
    failed = raw.get("failed_styles")
    if not isinstance(options, list) or not isinstance(failed, list):
        return None
    if not all(isinstance(f, str) for f in failed):
        return None
    out: list[SketchOptionOut] = []
    for item in options:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or not isinstance(item.get("style"), str)
            or not isinstance(item.get("storage_key"), str)
            or not _is_int(item.get("width"))
            or not _is_int(item.get("height"))
        ):
            return None
        out.append(
            SketchOptionOut(
                id=item["id"],
                style=item["style"],
                image_url=sign(item["storage_key"]),
                width=item["width"],
                height=item["height"],
            )
        )
    return SketchResultOut(options=out, failed_styles=list(failed))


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
    result: JobResultOut | SketchResultOut | None
    error: JobErrorOut | None

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return _iso(value)

    @field_serializer("finished_at")
    def _serialize_finished_at(self, value: datetime | None) -> str | None:
        return _iso(value) if value is not None else None

    @classmethod
    def from_domain(cls, job: Job, *, sign: Callable[[str], str] | None = None) -> Self:
        result: JobResultOut | SketchResultOut | None = None
        if job.status is JobStatus.SUCCEEDED and job.result is not None and job.type is JobType.SKETCH:
            result = _sketch_result(job.result, sign)
        elif job.status is JobStatus.SUCCEEDED and job.result is not None:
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
            error=JobErrorOut(code=job.error.code, detail=job.error.detail, stage=job.stage)
            if job.error
            else None,
        )


class JobSourceOut(BaseModel):
    type: Literal["upload", "sketch_option"]
    upload_id: str
    sketch_option_id: str | None


def _source(job: Job) -> JobSourceOut:
    """Read params first: the sketch_option_id column is nulled when the sketch job is deleted."""
    if job.type is JobType.VECTOR:
        raw = job.params.get("source")
        if isinstance(raw, dict) and raw.get("type") == "sketch_option":
            option_id = raw.get("sketch_option_id")
            if isinstance(option_id, str):
                return JobSourceOut(type="sketch_option", upload_id=job.upload_id, sketch_option_id=option_id)
        if job.sketch_option_id is not None:
            return JobSourceOut(
                type="sketch_option", upload_id=job.upload_id, sketch_option_id=job.sketch_option_id
            )
    return JobSourceOut(type="upload", upload_id=job.upload_id, sketch_option_id=None)


class JobSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    url: str
    events_url: str
    type: Literal["vector", "sketch"]
    status: Literal["queued", "running", "succeeded", "failed", "canceled"]
    stage: str | None
    progress: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    expires_at: datetime
    source: JobSourceOut
    files: dict[str, str] | None
    sketch_options: int | None
    error: JobErrorOut | None

    @field_serializer("created_at", "expires_at")
    def _serialize_required_time(self, value: datetime) -> str:
        return _iso(value)

    @field_serializer("started_at", "finished_at")
    def _serialize_optional_time(self, value: datetime | None) -> str | None:
        return _iso(value) if value is not None else None

    @classmethod
    def from_domain(cls, job: Job) -> Self:
        files: dict[str, str] | None = None
        sketch_options: int | None = None
        if job.status is JobStatus.SUCCEEDED and job.result is not None:
            if job.type is JobType.SKETCH:
                options = job.result.get("options")
                sketch_options = len(options) if isinstance(options, list) else None
            else:
                raw_files = job.result.get("files")
                if isinstance(raw_files, dict):
                    files = {fmt: f"/v1/jobs/{job.id}/files/{fmt}" for fmt in _ordered_files(raw_files)}
        return cls(
            id=job.id,
            url=f"/v1/jobs/{job.id}",
            events_url=f"/v1/jobs/{job.id}/events",
            type=job.type.value,
            status=job.status.value,
            stage=job.stage,
            progress=job.progress,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            expires_at=job.expires_at,
            source=_source(job),
            files=files,
            sketch_options=sketch_options,
            error=JobErrorOut(code=job.error.code, detail=job.error.detail, stage=job.stage)
            if job.error
            else None,
        )


class JobListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[JobSummaryOut]
    next_cursor: str | None

    @classmethod
    def from_page(cls, page: JobPage) -> Self:
        return cls(items=[JobSummaryOut.from_domain(j) for j in page.items], next_cursor=page.next_cursor)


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
