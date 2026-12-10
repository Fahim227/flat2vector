from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import Job, JobType
from app.features.sketch_jobs.domain import SketchOption, SketchStyle
from app.features.sketch_jobs.service import SketchOptionQueryService
from app.shared.errors import NotFound
from tests.fakes import FakeClock, InMemoryStorage, JobStore, fake_sketch_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
OPT = "opt_" + "1".zfill(22)
ORPHAN = "opt_" + "2".zfill(22)


def _env() -> tuple[SketchOptionQueryService, FakeClock]:
    store = JobStore()
    store.jobs[JOB_ID] = Job.new(
        id=JOB_ID,
        type=JobType.SKETCH,
        upload_id="upl_x",
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    store.options[OPT] = SketchOption.new(
        id=OPT, job_id=JOB_ID, style=SketchStyle.CLEAN, width=1024, height=1024, now=NOW
    )
    store.options[ORPHAN] = SketchOption.new(
        id=ORPHAN, job_id="job_" + "9".zfill(22), style=SketchStyle.BOLD, width=1024, height=1024, now=NOW
    )
    clock = FakeClock(NOW)
    return SketchOptionQueryService(fake_sketch_uow_factory(store), InMemoryStorage(), clock), clock


async def test_returns_the_option_and_an_inline_signed_url() -> None:
    svc, _ = _env()
    option, url = await svc.get(OPT)
    assert option.id == OPT
    assert url == f"https://signed.test/sketches/{JOB_ID}/clean.png?ttl=900"


@pytest.mark.parametrize("option_id", ["bad", "opt_short", "opt_" + "9".zfill(22), ORPHAN])
async def test_not_found(option_id: str) -> None:
    svc, _ = _env()
    with pytest.raises(NotFound, match="Sketch option not found"):
        await svc.get(option_id)


async def test_expired_job() -> None:
    svc, clock = _env()
    clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound, match="Sketch option not found"):
        await svc.get(OPT)
