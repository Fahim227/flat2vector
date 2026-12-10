from datetime import UTC, datetime, timedelta

import pytest

from app.container import VectorSourceResolver
from app.features.jobs.domain import Job, JobType
from app.features.sketch_jobs.domain import SketchOption, SketchStyle
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import SourceImage, SourceRef
from app.shared.errors import NotFound
from tests.fakes import FakeClock, JobStore, UploadStore, fake_sketch_uow_factory, fake_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)
JOB_ID = "job_" + "1".zfill(22)
OPTION_ID = "opt_" + "1".zfill(22)
OPTION_KEY = f"sketches/{JOB_ID}/bold.png"


def _env() -> tuple[VectorSourceResolver, FakeClock]:
    store = UploadStore()
    store.uploads[UPLOAD_ID] = Upload.new(
        id=UPLOAD_ID,
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.FLAT_SKETCH,
        kind=ImageKind.FLAT_SKETCH,
        confidence=0.9,
        sha256="a" * 64,
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    jobs = JobStore()
    jobs.jobs[JOB_ID] = Job.new(
        id=JOB_ID,
        type=JobType.SKETCH,
        upload_id=UPLOAD_ID,
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    jobs.options[OPTION_ID] = SketchOption.new(
        id=OPTION_ID, job_id=JOB_ID, style=SketchStyle.BOLD, width=1024, height=1024, now=NOW
    )
    jobs.options["opt_" + "2".zfill(22)] = SketchOption.new(
        id="opt_" + "2".zfill(22),
        job_id="job_" + "7".zfill(22),  # its job is gone
        style=SketchStyle.CLEAN,
        width=1024,
        height=1024,
        now=NOW,
    )
    clock = FakeClock(NOW)
    return VectorSourceResolver(fake_uow_factory(store), fake_sketch_uow_factory(jobs), clock), clock


async def test_upload_ok() -> None:
    resolver, _ = _env()
    assert await resolver.resolve(SourceRef.upload(UPLOAD_ID)) == SourceImage(
        UPLOAD_ID, f"uploads/{UPLOAD_ID}/original.jpg"
    )


@pytest.mark.parametrize("upload_id", ["bad", "upl_" + "9".zfill(22)])
async def test_upload_malformed_and_unknown(upload_id: str) -> None:
    resolver, _ = _env()
    with pytest.raises(NotFound, match="Upload not found"):
        await resolver.resolve(SourceRef.upload(upload_id))


async def test_upload_expired() -> None:
    resolver, clock = _env()
    clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound, match="Upload not found"):
        await resolver.resolve(SourceRef.upload(UPLOAD_ID))


async def test_sketch_option_ok() -> None:
    resolver, _ = _env()
    assert await resolver.resolve(SourceRef.sketch_option(OPTION_ID)) == SourceImage(
        UPLOAD_ID, OPTION_KEY, OPTION_ID
    )


@pytest.mark.parametrize("option_id", ["bad", "opt_short", "opt_" + "9".zfill(22), "opt_" + "2".zfill(22)])
async def test_sketch_option_malformed_unknown_or_orphaned(option_id: str) -> None:
    resolver, _ = _env()
    with pytest.raises(NotFound, match="Sketch option not found"):
        await resolver.resolve(SourceRef.sketch_option(option_id))


async def test_sketch_option_of_an_expired_job() -> None:
    resolver, clock = _env()
    clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound, match="Sketch option not found"):
        await resolver.resolve(SourceRef.sketch_option(OPTION_ID))
