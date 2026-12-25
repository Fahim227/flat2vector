from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_job_query_service
from app.features.jobs.domain import Job, JobCursor, JobError, JobType
from app.features.jobs.service import JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.main import create_app
from app.shared.config import Settings
from app.shared.http.client_id import hash_client_id
from app.shared.http.client_ip import hash_ip
from tests.conftest import TEST_IP_SECRET
from tests.fakes import (
    FakeClock,
    FakeRateLimiter,
    InMemoryStorage,
    JobStore,
    fake_jobs_uow_factory,
    override_limits,
)

ClientFor = Callable[..., httpx.AsyncClient]
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
CID = "A" * 22
OTHER_CID = "B" * 22
HEADERS = {"X-Client-Id": CID}
UPLOAD_ID = "upl_" + "1".zfill(22)
OPT_ID = "opt_" + "7".zfill(22)


def _id(n: int) -> str:
    return "job_" + str(n).zfill(22)


class Env:
    def __init__(self, test_settings: Settings, limit: int = 1000) -> None:
        self.store = JobStore()
        self.limiter = FakeRateLimiter(limit=limit)
        self.service = JobQueryService(fake_jobs_uow_factory(self.store), InMemoryStorage(), FakeClock(NOW))
        self.app: FastAPI = create_app(test_settings)
        self.app.dependency_overrides[get_job_query_service] = lambda: self.service
        override_limits(self.app, self.limiter)

    def add(
        self,
        n: int,
        *,
        status: JobStatus = JobStatus.QUEUED,
        type: JobType = JobType.VECTOR,
        at: datetime = NOW,
        cid: str | None = CID,
        params: dict[str, object] | None = None,
        sketch_option_id: str | None = None,
    ) -> Job:
        job = Job.new(
            id=_id(n),
            type=type,
            upload_id=UPLOAD_ID,
            params=params if params is not None else {},
            client_ip_hash="h",
            now=at,
            ttl=timedelta(hours=24),
            sketch_option_id=sketch_option_id,
            client_id_hash=hash_client_id(cid, TEST_IP_SECRET) if cid is not None else None,
        )
        job.status = status
        self.store.jobs[job.id] = job
        return job


@pytest.fixture
def env(test_settings: Settings) -> Env:
    return Env(test_settings)


async def test_missing_header_is_422(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).get("/v1/jobs")
    assert r.status_code == 422
    assert r.json()["errors"][0]["loc"] == ["header", "X-Client-Id"]


@pytest.mark.parametrize("value", ["short", "x" * 65, "a" * 21 + "!"])
async def test_malformed_header_is_422(env: Env, client_for: ClientFor, value: str) -> None:
    r = await client_for(env.app).get("/v1/jobs", headers={"X-Client-Id": value})
    assert r.status_code == 422
    assert r.json()["errors"][0]["loc"] == ["header", "X-Client-Id"]


async def test_empty_list(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).get("/v1/jobs", headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == {"items": [], "next_cursor": None}


async def test_scoping_by_client_id(env: Env, client_for: ClientFor) -> None:
    env.add(1)
    env.add(2, cid=OTHER_CID)
    env.add(3, cid=None)
    c = client_for(env.app)
    mine = await c.get("/v1/jobs", headers=HEADERS)
    theirs = await c.get("/v1/jobs", headers={"X-Client-Id": OTHER_CID})
    assert [i["id"] for i in mine.json()["items"]] == [_id(1)]
    assert [i["id"] for i in theirs.json()["items"]] == [_id(2)]


async def test_succeeded_vector_item(env: Env, client_for: ClientFor) -> None:
    job = env.add(
        1, status=JobStatus.SUCCEEDED, params={"source": {"type": "upload", "upload_id": UPLOAD_ID}}
    )
    job.started_at = NOW + timedelta(seconds=1)
    job.finished_at = NOW + timedelta(seconds=20)
    job.stage, job.progress = "done", 100
    job.result = {"files": {"pdf": "results/x/v.pdf", "svg": "results/x/v.svg"}, "garments": 1}
    r = await client_for(env.app).get("/v1/jobs", headers=HEADERS)
    assert r.json() == {
        "items": [
            {
                "id": _id(1),
                "url": f"/v1/jobs/{_id(1)}",
                "events_url": f"/v1/jobs/{_id(1)}/events",
                "type": "vector",
                "status": "succeeded",
                "stage": "done",
                "progress": 100,
                "created_at": "2026-01-01T12:00:00Z",
                "started_at": "2026-01-01T12:00:01Z",
                "finished_at": "2026-01-01T12:00:20Z",
                "expires_at": "2026-01-02T12:00:00Z",
                "source": {"type": "upload", "upload_id": UPLOAD_ID, "sketch_option_id": None},
                "files": {"svg": f"/v1/jobs/{_id(1)}/files/svg", "pdf": f"/v1/jobs/{_id(1)}/files/pdf"},
                "sketch_options": None,
                "error": None,
            }
        ],
        "next_cursor": None,
    }
    assert "signed.test" not in r.text


async def test_succeeded_sketch_item(env: Env, client_for: ClientFor) -> None:
    job = env.add(2, status=JobStatus.SUCCEEDED, type=JobType.SKETCH)
    job.started_at = NOW
    job.finished_at = NOW + timedelta(seconds=40)
    job.stage, job.progress = "done", 100
    job.result = {
        "options": [
            {"id": OPT_ID, "style": "clean", "storage_key": "sketches/x/clean.png", "width": 1, "height": 1},
            {"id": OPT_ID, "style": "bold", "storage_key": "sketches/x/bold.png", "width": 1, "height": 1},
        ],
        "failed_styles": [],
    }
    r = await client_for(env.app).get("/v1/jobs", headers=HEADERS)
    item = r.json()["items"][0]
    assert item["type"] == "sketch"
    assert item["files"] is None
    assert item["sketch_options"] == 2
    assert item["source"] == {"type": "upload", "upload_id": UPLOAD_ID, "sketch_option_id": None}
    assert "signed.test" not in r.text
    assert "storage_key" not in r.text


async def test_failed_item(env: Env, client_for: ClientFor) -> None:
    job = env.add(3, status=JobStatus.FAILED)
    job.error = JobError("vectorize_failed", "The vectoriser failed on this image.")
    job.stage, job.progress = "curves", 60
    job.started_at = NOW
    job.finished_at = NOW + timedelta(seconds=5)
    item = (await client_for(env.app).get("/v1/jobs", headers=HEADERS)).json()["items"][0]
    assert item["error"] == {
        "code": "vectorize_failed",
        "detail": "The vectoriser failed on this image.",
        "stage": "curves",
    }
    assert item["files"] is None
    assert item["sketch_options"] is None
    assert item["status"] == "failed"


async def test_queued_item(env: Env, client_for: ClientFor) -> None:
    env.add(4)
    item = (await client_for(env.app).get("/v1/jobs", headers=HEADERS)).json()["items"][0]
    assert (item["status"], item["stage"], item["progress"]) == ("queued", None, 0)
    assert (item["started_at"], item["finished_at"]) == (None, None)
    assert item["error"] is None


async def test_repeated_status_and_type_filters(env: Env, client_for: ClientFor) -> None:
    env.add(1, status=JobStatus.QUEUED, at=NOW - timedelta(minutes=3))
    env.add(2, status=JobStatus.RUNNING, at=NOW - timedelta(minutes=2))
    env.add(3, status=JobStatus.SUCCEEDED, at=NOW - timedelta(minutes=1))
    env.add(4, status=JobStatus.RUNNING, type=JobType.SKETCH)
    c = client_for(env.app)
    active = await c.get("/v1/jobs?status=queued&status=running", headers=HEADERS)
    assert [i["id"] for i in active.json()["items"]] == [_id(4), _id(2), _id(1)]
    sketches = await c.get("/v1/jobs?type=sketch", headers=HEADERS)
    assert [i["id"] for i in sketches.json()["items"]] == [_id(4)]
    one = await c.get("/v1/jobs?status=succeeded", headers=HEADERS)
    assert [i["id"] for i in one.json()["items"]] == [_id(3)]


async def test_time_window_with_z_offsets(env: Env, client_for: ClientFor) -> None:
    env.add(1, at=NOW - timedelta(minutes=3))
    env.add(2, at=NOW - timedelta(minutes=2))
    env.add(3, at=NOW - timedelta(minutes=1))
    c = client_for(env.app)
    r = await c.get(
        "/v1/jobs",
        params={"created_after": "2026-01-01T11:57:00Z", "created_before": "2026-01-01T11:59:00Z"},
        headers=HEADERS,
    )
    assert [i["id"] for i in r.json()["items"]] == [_id(2), _id(1)]
    plus = await c.get("/v1/jobs", params={"created_after": "2026-01-01T12:58:30+01:00"}, headers=HEADERS)
    assert [i["id"] for i in plus.json()["items"]] == [_id(3)]
    inverted = await c.get(
        "/v1/jobs",
        params={"created_after": "2026-01-01T11:59:00Z", "created_before": "2026-01-01T11:57:00Z"},
        headers=HEADERS,
    )
    assert inverted.status_code == 200
    assert inverted.json() == {"items": [], "next_cursor": None}


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=101",
        "status=done",
        "type=x",
        "created_after=2026-01-01T11:57:00",
        "created_before=2026-01-01",
        "cursor=",
    ],
)
async def test_bad_query_is_422(env: Env, client_for: ClientFor, query: str) -> None:
    r = await client_for(env.app).get(f"/v1/jobs?{query}", headers=HEADERS)
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"


async def test_naive_datetime_in_created_after_is_422_with_query_loc(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).get("/v1/jobs?created_after=2026-01-01T11:57:00", headers=HEADERS)
    assert r.json()["errors"][0]["loc"] == ["query", "created_after"]


@pytest.mark.parametrize("cursor", ["garbage", "!!!", "MTpub3Rfam9i", "x" * 64])
async def test_bad_cursor_is_400_problem(env: Env, client_for: ClientFor, cursor: str) -> None:
    r = await client_for(env.app).get("/v1/jobs", params={"cursor": cursor}, headers=HEADERS)
    assert r.status_code == 400
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["code"] == "invalid_cursor"
    assert body["title"] == "Invalid cursor"
    assert body["detail"] == "The cursor is not valid. Start again without it."


async def test_full_walk_with_cursor(env: Env, client_for: ClientFor) -> None:
    for n in range(1, 8):
        env.add(n)  # all in the same second
    c = client_for(env.app)
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, str] = {"limit": "3"}
        if cursor:
            params["cursor"] = cursor
        body = (await c.get("/v1/jobs", params=params, headers=HEADERS)).json()
        pages += 1
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 3
    assert seen == [_id(n) for n in range(7, 0, -1)]


async def test_cursor_of_a_deleted_job_still_works(env: Env, client_for: ClientFor) -> None:
    env.add(1)
    env.add(2)
    cursor = JobCursor(NOW, _id(9)).encode()  # no such job
    r = await client_for(env.app).get("/v1/jobs", params={"cursor": cursor}, headers=HEADERS)
    assert [i["id"] for i in r.json()["items"]] == [_id(2), _id(1)]


async def test_sketch_option_source_falls_back_to_params(env: Env, client_for: ClientFor) -> None:
    env.add(
        1, params={"source": {"type": "sketch_option", "sketch_option_id": OPT_ID}}
    )  # column already NULL
    env.add(2, sketch_option_id=OPT_ID, params={})  # legacy params
    env.add(3, params={"source": "weird"})
    items = (await client_for(env.app).get("/v1/jobs", headers=HEADERS)).json()["items"]
    by_id = {i["id"]: i["source"] for i in items}
    option = {"type": "sketch_option", "upload_id": UPLOAD_ID, "sketch_option_id": OPT_ID}
    assert by_id[_id(1)] == option
    assert by_id[_id(2)] == option
    assert by_id[_id(3)] == {"type": "upload", "upload_id": UPLOAD_ID, "sketch_option_id": None}


async def test_expired_job_is_not_listed(env: Env, client_for: ClientFor) -> None:
    env.add(1, at=NOW - timedelta(hours=25))
    r = await client_for(env.app).get("/v1/jobs", headers=HEADERS)
    assert r.json()["items"] == []


async def test_counts_as_a_read_and_has_rate_limit_headers(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).get("/v1/jobs", headers=HEADERS)
    assert "ratelimit-limit" in r.headers
    assert [bucket for bucket, _ in env.limiter.hits] == ["reads"]
    assert env.limiter.hits[0][1] == hash_ip("127.0.0.1", TEST_IP_SECRET)


async def test_429_when_the_limit_is_exhausted(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, limit=1)
    c = client_for(env.app)
    await c.get("/v1/jobs", headers=HEADERS)
    r = await c.get("/v1/jobs", headers=HEADERS)
    assert r.status_code == 429
    assert r.json()["code"] == "rate_limited"
