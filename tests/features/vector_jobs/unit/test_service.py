from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.state_machine import JobStatus
from app.features.vector_jobs.domain import ExportFormat, SourceImage, SourceRef, VectorOptions
from app.features.vector_jobs.service import CreateVectorJob, VectorJobService
from app.shared.errors import NotFound
from tests.fakes import (
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakeSourceResolver,
    JobStore,
    fake_jobs_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)
OPTION_ID = "opt_" + "1".zfill(22)


class Env:
    def __init__(self) -> None:
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.resolver = FakeSourceResolver(
            {
                UPLOAD_ID: SourceImage(UPLOAD_ID, "uploads/x/original.jpg"),
                OPTION_ID: SourceImage(UPLOAD_ID, "sketches/job_x/bold.png", OPTION_ID),
            }
        )
        self.svc = VectorJobService(
            uow=fake_jobs_uow_factory(self.store),
            resolver=self.resolver,
            queue=self.queue,
            ids=FakeIds(),
            clock=FakeClock(NOW),
            ttl=timedelta(hours=24),
        )


async def test_happy_path_enqueues_once_after_commit() -> None:
    env = Env()
    job = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h" * 64))
    assert job.id == "job_" + "1".zfill(22)
    assert job.status is JobStatus.QUEUED
    assert job.params == {
        "source": {"type": "upload", "upload_id": UPLOAD_ID},
        "options": VectorOptions().to_params(),
    }
    assert job.expires_at == NOW + timedelta(hours=24)
    assert job.id in env.store.jobs
    assert env.queue.enqueued == [(job.id, True)]  # the row was committed before the enqueue


async def test_custom_options_are_persisted() -> None:
    env = Env()
    options = VectorOptions(detect_stitching=False, formats=(ExportFormat.ZIP, ExportFormat.PDF))
    job = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h", options))
    assert job.params["options"] == {
        "detect_stitching": False,
        "separate_hardware": True,
        "keep_line_weights": False,
        "formats": ["zip", "pdf"],
    }
    assert env.store.jobs[job.id].params == job.params


async def test_unknown_upload_stores_and_enqueues_nothing() -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.svc.create(CreateVectorJob(SourceRef.upload("upl_" + "9".zfill(22)), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_failed_commit_enqueues_nothing() -> None:
    env = Env()
    env.store.fail_commit = RuntimeError("db down")
    with pytest.raises(RuntimeError):
        await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_sketch_option_source_sets_the_option_and_keeps_the_upload() -> None:
    env = Env()
    job = await env.svc.create(CreateVectorJob(SourceRef.sketch_option(OPTION_ID), "h"))
    assert job.sketch_option_id == OPTION_ID
    assert job.upload_id == UPLOAD_ID
    assert job.params == {
        "source": {"type": "sketch_option", "sketch_option_id": OPTION_ID},
        "options": VectorOptions().to_params(),
    }
    assert env.store.jobs[job.id].sketch_option_id == OPTION_ID
    assert env.queue.enqueued == [(job.id, True)]


async def test_upload_source_has_no_sketch_option() -> None:
    env = Env()
    job = await env.svc.create(CreateVectorJob(SourceRef.upload(UPLOAD_ID), "h"))
    assert job.sketch_option_id is None


async def test_unknown_sketch_option_is_not_found() -> None:
    env = Env()
    with pytest.raises(NotFound, match="Sketch option not found"):
        await env.svc.create(CreateVectorJob(SourceRef.sketch_option("opt_" + "9".zfill(22)), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []
