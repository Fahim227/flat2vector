from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_job_query_service
from app.features.jobs.domain import Job, JobError, JobType
from app.features.jobs.service import JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.main import create_app
from app.shared.config import Settings
from tests.fakes import FakeClock, InMemoryStorage, JobStore, fake_jobs_uow_factory

ClientFor = Callable[..., httpx.AsyncClient]
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
KEY = f"results/{JOB_ID}/vector.svg"


def _job(status: JobStatus, legacy: bool = False) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    job.status = status
    if status is JobStatus.SUCCEEDED:
        job.result = {
            "files": {"svg": KEY, "pdf": f"results/{JOB_ID}/vector.pdf"},
            "garments": 2,
            "layers": [{"name": "Outer lines", "paths": 2}, {"name": "Seams", "paths": 5}],
            "accuracy": {"line_f1": 0.999},
        }
        if legacy:  # stored by B2/B3
            job.result = {"files": {"svg": KEY}, "layers": {"garments": 2}, "accuracy": None}
        job.stage, job.progress, job.finished_at = "done", 100, NOW + timedelta(seconds=30)
    if status is JobStatus.FAILED:
        job.error = JobError("vectorize_failed", "The vectoriser failed on this image.")
        job.finished_at = NOW + timedelta(seconds=5)
    return job


class Env:
    def __init__(self, test_settings: Settings, status: JobStatus | None, legacy: bool = False) -> None:
        self.store = JobStore()
        if status is not None:
            self.store.jobs[JOB_ID] = _job(status, legacy)
        self.clock = FakeClock(NOW)
        self.service = JobQueryService(fake_jobs_uow_factory(self.store), InMemoryStorage(), self.clock)
        self.app: FastAPI = create_app(test_settings)
        self.app.dependency_overrides[get_job_query_service] = lambda: self.service


@pytest.fixture
def make_env(test_settings: Settings) -> Callable[..., Env]:
    return lambda status, legacy=False: Env(test_settings, status, legacy)


async def test_get_queued(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.QUEUED).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert r.status_code == 200
    assert r.json() == {
        "id": JOB_ID,
        "events_url": f"/v1/jobs/{JOB_ID}/events",
        "type": "vector",
        "status": "queued",
        "stage": None,
        "progress": 0,
        "created_at": "2026-01-01T12:00:00Z",
        "finished_at": None,
        "result": None,
        "error": None,
    }


async def test_get_succeeded_exposes_files_layers_and_accuracy(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    body = r.json()
    assert (body["status"], body["stage"], body["progress"]) == ("succeeded", "done", 100)
    assert body["finished_at"] == "2026-01-01T12:00:30Z"
    assert body["result"] == {
        "files": {"svg": f"/v1/jobs/{JOB_ID}/files/svg", "pdf": f"/v1/jobs/{JOB_ID}/files/pdf"},
        "garments": 2,
        "layers": [{"name": "Outer lines", "paths": 2}, {"name": "Seams", "paths": 5}],
        "accuracy": {"line_f1": 0.999},
    }
    assert body["error"] is None


async def test_files_come_back_in_canonical_order(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(JobStatus.SUCCEEDED)
    env.store.jobs[JOB_ID].result = {  # the order JSONB hands back
        "files": {"eps": "k", "pdf": "k", "png": "k", "svg": "k", "zip": "k"},
        "garments": None,
        "layers": [],
        "accuracy": None,
    }
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert list(r.json()["result"]["files"]) == ["svg", "pdf", "eps", "png", "zip"]


async def test_get_succeeded_legacy_result_renders_nulls(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED, legacy=True).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert r.json()["result"] == {
        "files": {"svg": f"/v1/jobs/{JOB_ID}/files/svg"},
        "garments": None,
        "layers": None,
        "accuracy": None,
    }


async def test_get_failed(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.FAILED).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    body = r.json()
    assert body["status"] == "failed"
    assert body["result"] is None
    assert body["error"] == {"code": "vectorize_failed", "detail": "The vectoriser failed on this image."}


@pytest.mark.parametrize("job_id", ["job_" + "9".zfill(22), "malformed"])
async def test_get_unknown_or_malformed_is_404(
    make_env: Callable[..., Env], client_for: ClientFor, job_id: str
) -> None:
    async with client_for(make_env(JobStatus.QUEUED).app) as c:
        r = await c.get(f"/v1/jobs/{job_id}")
    assert r.status_code == 404


async def test_get_expired_is_404(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    env = make_env(JobStatus.SUCCEEDED)
    env.clock.set(NOW + timedelta(hours=24))
    async with client_for(env.app) as c:
        assert (await c.get(f"/v1/jobs/{JOB_ID}")).status_code == 404
        assert (await c.get(f"/v1/jobs/{JOB_ID}/files/svg")).status_code == 404


async def test_file_redirects_for_pdf(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}/files/pdf")
    assert r.status_code == 302
    assert (
        r.headers["Location"]
        == f"https://signed.test/results/{JOB_ID}/vector.pdf?ttl=900&download={JOB_ID}.pdf"
    )


async def test_file_redirects_to_signed_url(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}/files/svg")
    assert r.status_code == 302
    assert r.headers["Location"] == f"https://signed.test/{KEY}?ttl=900&download={JOB_ID}.svg"


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.FAILED])
async def test_file_409_unless_succeeded(
    make_env: Callable[..., Env], client_for: ClientFor, status: JobStatus
) -> None:
    async with client_for(make_env(status).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}/files/svg")
    assert r.status_code == 409
    assert r.json()["code"] == "invalid_state"


async def test_file_404_for_unknown_format(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}/files/eps")
    assert r.status_code == 404
