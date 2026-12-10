from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import JobType
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.domain import AiDisabled, GarmentType, PhotoSource, SketchParams, SketchStyle
from app.features.sketch_jobs.service import CreateSketchJob, SketchJobService
from app.shared.errors import NotFound
from tests.fakes import (
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakePhotoResolver,
    JobStore,
    fake_sketch_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)


class Env:
    def __init__(self, ai_enabled: bool = True) -> None:
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.photos = FakePhotoResolver({UPLOAD_ID: PhotoSource(UPLOAD_ID, "uploads/x/original.jpg")})
        self.svc = SketchJobService(
            uow=fake_sketch_uow_factory(self.store),
            photos=self.photos,
            queue=self.queue,
            ids=FakeIds(),
            clock=FakeClock(NOW),
            ttl=timedelta(hours=24),
            ai_enabled=ai_enabled,
        )


async def test_disabled_runs_nothing() -> None:
    env = Env(ai_enabled=False)
    with pytest.raises(AiDisabled):
        await env.svc.create(CreateSketchJob(UPLOAD_ID, "h"))
    assert env.photos.calls == []
    assert env.store.jobs == {}
    assert env.store.committed == 0
    assert env.queue.enqueued == []


async def test_unknown_upload() -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.svc.create(CreateSketchJob("upl_" + "9".zfill(22), "h"))
    assert env.store.jobs == {}
    assert env.queue.enqueued == []


async def test_happy_path() -> None:
    env = Env()
    params = SketchParams(GarmentType.JACKET, (SketchStyle.BOLD, SketchStyle.TECHNICAL))
    job = await env.svc.create(CreateSketchJob(UPLOAD_ID, "h" * 64, params))
    assert job.type is JobType.SKETCH
    assert job.status is JobStatus.QUEUED
    assert job.upload_id == UPLOAD_ID
    assert job.params == {
        "garment_type": "jacket",
        "styles": ["bold", "technical"],
        "prompt_version": "technical_flat_v1",
    }
    assert job.expires_at == job.created_at + timedelta(hours=24)
    assert env.queue.enqueued == [(job.id, True)]
    assert job.id in env.store.jobs
