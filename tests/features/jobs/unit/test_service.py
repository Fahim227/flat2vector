from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import Job, JobType
from app.features.jobs.service import JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import InvalidState, NotFound
from tests.fakes import FakeClock, InMemoryStorage, JobStore, fake_jobs_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)


def _job(status: JobStatus = JobStatus.QUEUED, result: dict[str, object] | None = None) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h" * 64,
        now=NOW,
        ttl=timedelta(hours=24),
    )
    job.status = status
    job.result = result
    return job


class Env:
    def __init__(self, job: Job | None = None) -> None:
        self.store = JobStore()
        if job is not None:
            self.store.jobs[job.id] = job
        self.clock = FakeClock(NOW)
        self.svc = JobQueryService(fake_jobs_uow_factory(self.store), InMemoryStorage(), self.clock)


async def test_get_ok() -> None:
    env = Env(_job())
    assert (await env.svc.get(JOB_ID)).id == JOB_ID


@pytest.mark.parametrize("job_id", ["nope", "job_short", "job_" + "!" * 22])
async def test_get_malformed(job_id: str) -> None:
    with pytest.raises(NotFound):
        await Env(_job()).svc.get(job_id)


async def test_get_unknown() -> None:
    with pytest.raises(NotFound):
        await Env().svc.get(JOB_ID)


async def test_get_expired() -> None:
    env = Env(_job())
    env.clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound):
        await env.svc.get(JOB_ID)


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.FAILED])
async def test_file_url_409_unless_succeeded(status: JobStatus) -> None:
    with pytest.raises(InvalidState):
        await Env(_job(status)).svc.file_url(JOB_ID, "svg")


async def test_file_url_404_for_job_before_status() -> None:
    with pytest.raises(NotFound):
        await Env().svc.file_url(JOB_ID, "svg")


async def test_file_url_404_for_unknown_format() -> None:
    env = Env(_job(JobStatus.SUCCEEDED, {"files": {"svg": "results/x/vector.svg"}}))
    with pytest.raises(NotFound):
        await env.svc.file_url(JOB_ID, "pdf")


async def test_file_url_passes_download_name() -> None:
    env = Env(_job(JobStatus.SUCCEEDED, {"files": {"svg": "results/x/vector.svg"}}))
    url = await env.svc.file_url(JOB_ID, "svg")
    assert url == f"https://signed.test/results/x/vector.svg?ttl=900&download={JOB_ID}.svg"
