from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.adapters import celery_queue
from app.features.jobs.adapters.celery_queue import CeleryJobQueue
from app.features.jobs.domain import Job, JobType
from app.shared.logging import request_id
from tests.fakes import FakeCelery

JOB_ID = "job_" + "1".zfill(22)


def _job(job_type: JobType = JobType.VECTOR) -> Job:
    return Job.new(
        id=JOB_ID,
        type=job_type,
        upload_id="u",
        params={},
        client_ip_hash="h",
        now=datetime(2026, 1, 1, tzinfo=UTC),
        ttl=timedelta(hours=1),
    )


def test_routes_vector_job_with_request_id() -> None:
    celery = FakeCelery()
    token = request_id.set("req-123")
    try:
        CeleryJobQueue(celery).enqueue(_job())  # type: ignore[arg-type]
    finally:
        request_id.reset(token)
    assert celery.sent == [
        {
            "name": "vector.run",
            "args": [JOB_ID],
            "queue": "vector",
            "task_id": JOB_ID,
            "headers": {"request_id": "req-123"},
        }
    ]


def test_no_header_without_request_id() -> None:
    celery = FakeCelery()
    CeleryJobQueue(celery).enqueue(_job())  # type: ignore[arg-type]
    assert celery.sent[0]["headers"] is None


def test_routes_sketch_job_to_the_ai_queue() -> None:
    celery = FakeCelery()
    token = request_id.set("req-9")
    try:
        CeleryJobQueue(celery).enqueue(_job(JobType.SKETCH))  # type: ignore[arg-type]
    finally:
        request_id.reset(token)
    assert celery.sent == [
        {
            "name": "sketch.run",
            "args": [JOB_ID],
            "queue": "ai",
            "task_id": JOB_ID,
            "headers": {"request_id": "req-9"},
        }
    ]


def test_unrouted_type_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(celery_queue, "_ROUTES", {})
    with pytest.raises(ValueError, match="sketch"):
        CeleryJobQueue(FakeCelery()).enqueue(_job(JobType.SKETCH))  # type: ignore[arg-type]


def test_revoke_broadcasts_the_job_id_as_the_task_id() -> None:
    celery = FakeCelery()
    CeleryJobQueue(celery).revoke(_job())  # type: ignore[arg-type]
    assert celery.control.revoked == [JOB_ID]
