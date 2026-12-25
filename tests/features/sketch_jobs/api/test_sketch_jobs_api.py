from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_sketch_job_service, get_sketch_option_service
from app.features.jobs.domain import IDEMPOTENCY_DIFFERENT_REQUEST, Job, JobType
from app.features.sketch_jobs.domain import AiBudgetUnavailable, PhotoSource, SketchOption, SketchStyle
from app.features.sketch_jobs.service import SketchJobService, SketchOptionQueryService
from app.main import create_app
from app.shared.config import Settings
from app.shared.http.client_id import hash_client_id
from app.shared.http.rate_limit import RecordingRateLimiter
from tests.conftest import TEST_IP_SECRET
from tests.fakes import (
    FakeAiBudget,
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakePhotoResolver,
    FakeRateLimiter,
    InMemoryStorage,
    JobStore,
    fake_sketch_uow_factory,
    override_limits,
)

ClientFor = Callable[..., httpx.AsyncClient]
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)
SKETCH_JOB_ID = "job_" + "5".zfill(22)
OPT = "opt_" + "1".zfill(22)
OUT_KEYS = {
    "id",
    "events_url",
    "type",
    "status",
    "stage",
    "progress",
    "created_at",
    "finished_at",
    "result",
    "error",
}


class Env:
    def __init__(
        self,
        test_settings: Settings,
        ai_enabled: bool = True,
        limit: int = 1000,
        budget: FakeAiBudget | None = None,
    ) -> None:
        self.limiter = FakeRateLimiter(limit=limit)
        self.budget = budget or FakeAiBudget()
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.clock = FakeClock(NOW)
        self.store.jobs[SKETCH_JOB_ID] = Job.new(
            id=SKETCH_JOB_ID,
            type=JobType.SKETCH,
            upload_id=UPLOAD_ID,
            params={},
            client_ip_hash="h",
            now=NOW,
            ttl=timedelta(hours=24),
        )
        self.store.options[OPT] = SketchOption.new(
            id=OPT, job_id=SKETCH_JOB_ID, style=SketchStyle.CLEAN, width=1024, height=1024, now=NOW
        )
        uow = fake_sketch_uow_factory(self.store)
        self.jobs = SketchJobService(
            uow=uow,
            photos=FakePhotoResolver({UPLOAD_ID: PhotoSource(UPLOAD_ID, "uploads/x/original.jpg")}),
            queue=self.queue,
            ids=FakeIds(),
            clock=self.clock,
            ttl=timedelta(hours=24),
            ai_enabled=ai_enabled,
            limiter=RecordingRateLimiter(self.limiter),
            budget=self.budget,
        )
        self.options = SketchOptionQueryService(uow, InMemoryStorage(), self.clock)
        self.app: FastAPI = create_app(test_settings)
        override_limits(self.app, self.limiter, self.budget)
        self.app.dependency_overrides[get_sketch_job_service] = lambda: self.jobs
        self.app.dependency_overrides[get_sketch_option_service] = lambda: self.options


@pytest.fixture
def env(test_settings: Settings) -> Env:
    return Env(test_settings)


def _body(**extra: object) -> dict[str, object]:
    return {"upload_id": UPLOAD_ID, **extra}


async def test_create_returns_202_with_location(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post(
            "/v1/sketch-jobs", json=_body(garment_type="jacket"), headers={"X-Request-Id": "rid-1"}
        )
    assert r.status_code == 202
    body = r.json()
    assert set(body) == OUT_KEYS
    job_id = "job_" + "1".zfill(22)
    assert (body["id"], body["type"], body["status"], body["progress"]) == (job_id, "sketch", "queued", 0)
    assert body["result"] is None
    assert r.headers["Location"] == f"/v1/jobs/{job_id}"
    assert r.headers["X-Request-Id"] == "rid-1"
    assert env.queue.enqueued == [(job_id, True)]
    assert env.store.jobs[job_id].params["garment_type"] == "jacket"


async def test_defaults_are_stored(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/sketch-jobs", json=_body())
    params = env.store.jobs[r.json()["id"]].params
    assert params == {
        "garment_type": "auto",
        "styles": ["technical", "clean", "bold"],
        "prompt_version": "technical_flat_v1",
        "budget": {"day": "2026-12-11", "images": 3, "unit_cost_micros": 39000},
    }


async def test_ai_disabled_is_503_problem(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, ai_enabled=False)
    async with client_for(env.app) as c:
        r = await c.post("/v1/sketch-jobs", json=_body())
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert (body["code"], body["status"]) == ("ai_disabled", 503)
    assert env.queue.enqueued == []


@pytest.mark.parametrize("upload_id", ["upl_" + "9".zfill(22), "malformed"])
async def test_unknown_or_malformed_upload_is_404(env: Env, client_for: ClientFor, upload_id: str) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/sketch-jobs", json=_body() | {"upload_id": upload_id})
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert env.queue.enqueued == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        _body(styles=[]),
        _body(styles=["technical", "clean", "bold", "technical"]),
        _body(styles=["bold", "bold"]),
        _body(styles=["sepia"]),
        _body(garment_type="hat"),
        _body(styles=None),
        _body(garment_type=None),
        _body(extra="x"),
    ],
)
async def test_invalid_bodies_are_422(env: Env, client_for: ClientFor, payload: dict[str, object]) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/sketch-jobs", json=payload)
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"
    assert env.queue.enqueued == []


async def test_validation_comes_before_the_disabled_check(
    test_settings: Settings, client_for: ClientFor
) -> None:
    env = Env(test_settings, ai_enabled=False)
    async with client_for(env.app) as c:
        r = await c.post("/v1/sketch-jobs", json=_body(styles=[]))
    assert r.status_code == 422


async def test_non_json_body_is_422(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/sketch-jobs", content=b"nope", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


async def test_get_option(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/sketch-options/{OPT}")
    assert r.status_code == 200
    assert r.json() == {
        "id": OPT,
        "job_id": SKETCH_JOB_ID,
        "style": "clean",
        "image_url": f"https://signed.test/sketches/{SKETCH_JOB_ID}/clean.png?ttl=900",
        "width": 1024,
        "height": 1024,
        "created_at": "2026-01-01T12:00:00Z",
    }


@pytest.mark.parametrize("option_id", ["malformed", "opt_" + "9".zfill(22)])
async def test_get_option_unknown_is_404(env: Env, client_for: ClientFor, option_id: str) -> None:
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/sketch-options/{option_id}")
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


async def test_get_option_of_an_expired_job_is_404(env: Env, client_for: ClientFor) -> None:
    env.clock.set(NOW + timedelta(hours=24))
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/sketch-options/{OPT}")
    assert r.status_code == 404


async def test_create_carries_rate_limit_headers(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, limit=5)
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body())
    assert r.status_code == 202
    assert r.headers["ratelimit-limit"] == "5"
    assert r.headers["ratelimit-remaining"] == "4"


async def test_429_problem_body_and_headers(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, limit=1)
    client = client_for(env.app)
    await client.post("/v1/sketch-jobs", json=_body())
    r = await client.post("/v1/sketch-jobs", json=_body())
    assert r.status_code == 429
    assert r.headers["retry-after"] == "60"
    assert r.headers["ratelimit-remaining"] == "0"
    body = r.json()
    assert body["code"] == "rate_limited"
    assert body["title"] == "Too many sketch requests"
    assert body["detail"] == "You can generate 1 sketch sets a day. Try again in 1 min."
    assert len(env.store.jobs) == 2  # the seeded job + the first request


async def test_budget_exhausted_is_503_with_retry_after(
    test_settings: Settings, client_for: ClientFor
) -> None:
    env = Env(test_settings, budget=FakeAiBudget(cap_images=2))
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body())
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.headers["retry-after"] == "3600"
    assert r.headers["ratelimit-limit"]  # the sketch bucket hit counted
    body = r.json()
    assert body["code"] == "ai_budget_exhausted"
    assert body["title"] == "AI budget used up"
    assert body["detail"] == (
        "Today's AI budget is used up. Try again in 1 h, after 00:00 UTC. "
        "Converting sketches to vectors still works."
    )
    assert env.queue.enqueued == []


async def test_budget_unavailable_is_503_service_unavailable(
    test_settings: Settings, client_for: ClientFor
) -> None:
    env = Env(test_settings, budget=FakeAiBudget(fail=AiBudgetUnavailable()))
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body())
    assert r.status_code == 503
    body = r.json()
    assert body["code"] == "service_unavailable"
    assert body["title"] == "Service unavailable"
    assert body["detail"] == "The AI budget could not be checked. Try again later."
    assert "retry-after" not in r.headers


async def test_idempotency_replay_and_conflict(env: Env, client_for: ClientFor) -> None:
    client = client_for(env.app)
    headers = {"Idempotency-Key": "abc"}
    first = await client.post("/v1/sketch-jobs", json=_body(), headers=headers)
    second = await client.post("/v1/sketch-jobs", json=_body(), headers=headers)
    assert second.status_code == 202
    assert second.json()["id"] == first.json()["id"]
    assert second.headers["location"] == first.headers["location"]
    assert "ratelimit-limit" not in second.headers
    assert len(env.budget.reserved) == 1
    other = await client.post("/v1/sketch-jobs", json=_body(garment_type="polo"), headers=headers)
    assert other.status_code == 409
    assert other.json()["code"] == "idempotency_conflict"
    assert other.json()["detail"] == IDEMPOTENCY_DIFFERENT_REQUEST


@pytest.mark.parametrize("key", ["", "k" * 65, "a b", "é"])
async def test_bad_idempotency_key_is_422(env: Env, client_for: ClientFor, key: str) -> None:
    headers = [(b"Idempotency-Key", key.encode("utf-8"))]
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body(), headers=headers)
    assert r.status_code == 422
    assert r.json()["errors"][0]["loc"] == ["header", "Idempotency-Key"]
    assert env.limiter.hits == []
    assert env.budget.reserved == []


async def test_option_read_is_rate_limited(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, limit=1)
    client = client_for(env.app)
    assert (await client.get(f"/v1/sketch-options/{OPT}")).status_code == 200
    r = await client.get(f"/v1/sketch-options/{OPT}")
    assert r.status_code == 429
    assert r.json()["detail"] == "You can make 1 requests a minute. Try again in 1 min."


CLIENT_ID = "A" * 22


async def test_client_id_header_sets_the_owner(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body(), headers={"X-Client-Id": CLIENT_ID})
    assert r.status_code == 202
    assert env.store.jobs[r.json()["id"]].client_id_hash == hash_client_id(CLIENT_ID, TEST_IP_SECRET)


async def test_no_client_id_header_leaves_no_owner(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body())
    assert env.store.jobs[r.json()["id"]].client_id_hash is None


@pytest.mark.parametrize("value", ["short", "x" * 65, "a" * 21 + "!"])
async def test_bad_client_id_is_422_and_no_job(env: Env, client_for: ClientFor, value: str) -> None:
    before = set(env.store.jobs)
    r = await client_for(env.app).post("/v1/sketch-jobs", json=_body(), headers={"X-Client-Id": value})
    assert r.status_code == 422
    assert r.json()["errors"][0]["loc"] == ["header", "X-Client-Id"]
    assert set(env.store.jobs) == before
    assert env.limiter.hits == []


async def test_replay_with_another_client_id_keeps_the_first_owner(env: Env, client_for: ClientFor) -> None:
    c = client_for(env.app)
    key = {"Idempotency-Key": "owner-k"}
    first = await c.post("/v1/sketch-jobs", json=_body(), headers={**key, "X-Client-Id": CLIENT_ID})
    second = await c.post("/v1/sketch-jobs", json=_body(), headers={**key, "X-Client-Id": "B" * 22})
    assert second.json()["id"] == first.json()["id"]
    assert env.store.jobs[first.json()["id"]].client_id_hash == hash_client_id(CLIENT_ID, TEST_IP_SECRET)
