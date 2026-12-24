from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_job_cancel_service, get_job_events_service, get_job_query_service
from app.features.jobs.domain import Job, JobError, JobType
from app.features.jobs.service import JobCancelService, JobEventsService, JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import JobStopNotifier
from app.main import create_app
from app.shared.config import Settings
from tests.fakes import (
    FakeCancelFlags,
    FakeClock,
    FakeJobQueue,
    FakeProgressBus,
    FakeRateLimiter,
    InMemoryStorage,
    JobStore,
    fake_jobs_uow_factory,
    override_limits,
)

ClientFor = Callable[..., httpx.AsyncClient]
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
KEY = f"results/{JOB_ID}/vector.svg"
SKETCH_KEY = f"sketches/{JOB_ID}/technical.png"
SKETCH_RESULT = {
    "options": [
        {
            "id": "opt_" + "1".zfill(22),
            "style": "technical",
            "storage_key": SKETCH_KEY,
            "width": 1024,
            "height": 1024,
        }
    ],
    "failed_styles": ["bold"],
    "usage": {"calls": 3, "images": 1, "estimated_cost_usd": 0.039},
}


def _job(status: JobStatus, legacy: bool = False, sketch: bool = False) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.SKETCH if sketch else JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    job.status = status
    if status is JobStatus.SUCCEEDED and sketch:
        job.result = SKETCH_RESULT
        job.stage, job.progress, job.finished_at = "done", 100, NOW + timedelta(seconds=30)
    elif status is JobStatus.SUCCEEDED:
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
        job.stage, job.progress = "curves", 60
        job.finished_at = NOW + timedelta(seconds=5)
    return job


class Env:
    def __init__(
        self,
        test_settings: Settings,
        status: JobStatus | None,
        legacy: bool = False,
        sketch: bool = False,
        limit: int = 1000,
    ) -> None:
        self.store = JobStore()
        if status is not None:
            self.store.jobs[JOB_ID] = _job(status, legacy, sketch)
        self.clock = FakeClock(NOW)
        self.service = JobQueryService(fake_jobs_uow_factory(self.store), InMemoryStorage(), self.clock)
        self.queue = FakeJobQueue(self.store)
        self.bus = FakeProgressBus()
        self.cancel_service = JobCancelService(
            fake_jobs_uow_factory(self.store),
            self.queue,
            JobStopNotifier(FakeCancelFlags(), self.bus),
            self.clock,
        )
        self.events_service = JobEventsService(self.service, self.bus, heartbeat_s=15.0)
        self.app: FastAPI = create_app(test_settings)
        self.app.dependency_overrides[get_job_query_service] = lambda: self.service
        self.app.dependency_overrides[get_job_cancel_service] = lambda: self.cancel_service
        self.app.dependency_overrides[get_job_events_service] = lambda: self.events_service
        override_limits(self.app, FakeRateLimiter(limit=limit))


@pytest.fixture
def make_env(test_settings: Settings) -> Callable[..., Env]:
    return lambda status, legacy=False, sketch=False, limit=1000: Env(
        test_settings, status, legacy, sketch, limit
    )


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
    assert body["error"] == {
        "code": "vectorize_failed",
        "detail": "The vectoriser failed on this image.",
        "stage": "curves",
    }


async def test_get_failed_without_a_saved_stage_has_a_null_stage(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(JobStatus.FAILED)
    env.store.jobs[JOB_ID].stage = None
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert r.json()["error"]["stage"] is None


async def test_get_failed_sketch_job_reports_its_stage(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(JobStatus.FAILED, sketch=True)
    job = env.store.jobs[JOB_ID]
    job.error = JobError("ai_unavailable", "The AI service is unavailable.")
    job.stage = "generating"
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert r.json()["error"] == {
        "code": "ai_unavailable",
        "detail": "The AI service is unavailable.",
        "stage": "generating",
    }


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


async def test_get_succeeded_sketch_job_lists_options_with_signed_urls(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED, sketch=True).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    body = r.json()
    assert body["type"] == "sketch"
    assert body["result"] == {
        "options": [
            {
                "id": "opt_" + "1".zfill(22),
                "style": "technical",
                "image_url": f"https://signed.test/{SKETCH_KEY}?ttl=900",
                "width": 1024,
                "height": 1024,
            }
        ],
        "failed_styles": ["bold"],
    }


@pytest.mark.parametrize(
    "result",
    [
        {"failed_styles": []},
        {"options": "x", "failed_styles": []},
        {"options": [], "failed_styles": "x"},
        {"options": [], "failed_styles": [1]},
        {"options": ["x"], "failed_styles": []},
        {
            "options": [{"id": "o", "style": "bold", "storage_key": "k", "width": True, "height": 1}],
            "failed_styles": [],
        },
        {"options": [{"id": "o", "style": "bold", "width": 1, "height": 1}], "failed_styles": []},
    ],
)
async def test_malformed_sketch_result_renders_null(
    make_env: Callable[..., Env], client_for: ClientFor, result: dict[str, object]
) -> None:
    env = make_env(JobStatus.SUCCEEDED, sketch=True)
    env.store.jobs[JOB_ID].result = result
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert r.status_code == 200
    assert r.json()["result"] is None


async def test_queued_sketch_job_has_no_result(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.QUEUED, sketch=True).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}")
    assert (r.json()["type"], r.json()["result"]) == ("sketch", None)


async def test_a_sketch_job_has_no_files(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async with client_for(make_env(JobStatus.SUCCEEDED, sketch=True).app) as c:
        r = await c.get(f"/v1/jobs/{JOB_ID}/files/svg")
    assert r.status_code == 404


async def test_get_job_carries_read_rate_limit_headers(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(JobStatus.QUEUED, limit=120)
    r = await client_for(env.app).get(f"/v1/jobs/{JOB_ID}")
    assert r.status_code == 200
    assert r.headers["ratelimit-limit"] == "120"
    assert r.headers["ratelimit-remaining"] == "119"


@pytest.mark.parametrize("suffix", ["", "/files/svg"])
async def test_second_read_is_429_when_limit_is_one(
    make_env: Callable[..., Env], client_for: ClientFor, suffix: str
) -> None:
    client = client_for(make_env(JobStatus.SUCCEEDED, limit=1).app)
    await client.get(f"/v1/jobs/{JOB_ID}{suffix}", follow_redirects=False)
    r = await client.get(f"/v1/jobs/{JOB_ID}{suffix}", follow_redirects=False)
    assert r.status_code == 429
    body = r.json()
    assert body["code"] == "rate_limited"
    assert body["detail"] == "You can make 1 requests a minute. Try again in 1 min."
    assert r.headers["retry-after"] == "60"


async def test_cancel_queued_job_is_202_with_the_canceled_job(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(JobStatus.QUEUED, limit=120)
    r = await client_for(env.app).post(f"/v1/jobs/{JOB_ID}/cancel")
    assert r.status_code == 202
    assert r.json() == {
        "id": JOB_ID,
        "events_url": f"/v1/jobs/{JOB_ID}/events",
        "type": "vector",
        "status": "canceled",
        "stage": None,
        "progress": 0,
        "created_at": "2026-01-01T12:00:00Z",
        "finished_at": "2026-01-01T12:00:00Z",
        "result": None,
        "error": None,
    }
    assert r.headers["ratelimit-limit"] == "120"
    assert r.headers["ratelimit-remaining"] == "119"
    assert env.queue.revoked == [JOB_ID]


async def test_cancel_twice_is_409(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    client = client_for(make_env(JobStatus.QUEUED).app)
    await client.post(f"/v1/jobs/{JOB_ID}/cancel")
    r = await client.post(f"/v1/jobs/{JOB_ID}/cancel")
    assert r.status_code == 409
    body = r.json()
    assert body["type"] == "https://flat2vector.app/errors/invalid_state"
    assert body["status"] == 409
    assert body["code"] == "invalid_state"
    assert body["detail"] == "Only a queued or running job can be canceled."
    assert "request_id" in body


async def test_cancel_succeeded_job_is_409(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    r = await client_for(make_env(JobStatus.SUCCEEDED).app).post(f"/v1/jobs/{JOB_ID}/cancel")
    assert r.status_code == 409
    assert r.json()["code"] == "invalid_state"


@pytest.mark.parametrize("job_id", ["nope", "job_" + "9".zfill(22)])
async def test_cancel_unknown_or_malformed_is_404(
    make_env: Callable[..., Env], client_for: ClientFor, job_id: str
) -> None:
    r = await client_for(make_env(JobStatus.QUEUED).app).post(f"/v1/jobs/{job_id}/cancel")
    assert r.status_code == 404
    assert r.json()["detail"] == "Job not found"


async def test_cancel_second_request_is_429_when_limit_is_one(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    client = client_for(make_env(JobStatus.QUEUED, limit=1).app)
    await client.post(f"/v1/jobs/{JOB_ID}/cancel")
    r = await client.post(f"/v1/jobs/{JOB_ID}/cancel")
    assert r.status_code == 429


async def test_get_and_events_show_canceled(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    client = client_for(make_env(JobStatus.QUEUED).app)
    await client.post(f"/v1/jobs/{JOB_ID}/cancel")
    assert (await client.get(f"/v1/jobs/{JOB_ID}")).json()["status"] == "canceled"
    r = await client.get(f"/v1/jobs/{JOB_ID}/events")
    frames = [f for f in r.text.split("\n\n") if f]
    assert frames[-1].startswith("id: 1\nevent: canceled\n")
    assert '"status":"canceled"' in frames[-1]
    assert '"message":null' in frames[-1]
