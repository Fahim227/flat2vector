from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_vector_job_service
from app.features.jobs.domain import IDEMPOTENCY_DIFFERENT_REQUEST
from app.features.vector_jobs.domain import ExportFormat, SourceImage, VectorOptions
from app.features.vector_jobs.service import VectorJobService
from app.main import create_app
from app.shared.config import Settings
from app.shared.http.client_id import hash_client_id
from app.shared.http.rate_limit import RecordingRateLimiter
from tests.conftest import TEST_IP_SECRET
from tests.fakes import (
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakeRateLimiter,
    FakeSourceResolver,
    JobStore,
    fake_jobs_uow_factory,
    override_limits,
)

ClientFor = Callable[..., httpx.AsyncClient]
UPLOAD_ID = "upl_" + "1".zfill(22)
OPTION_ID = "opt_" + "1".zfill(22)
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
    def __init__(self, test_settings: Settings, limit: int = 1000) -> None:
        self.limiter = FakeRateLimiter(limit=limit)
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.service = VectorJobService(
            uow=fake_jobs_uow_factory(self.store),
            resolver=FakeSourceResolver(
                {
                    UPLOAD_ID: SourceImage(UPLOAD_ID, "uploads/x/original.jpg"),
                    OPTION_ID: SourceImage(UPLOAD_ID, "sketches/job_x/bold.png", OPTION_ID),
                }
            ),
            queue=self.queue,
            ids=FakeIds(),
            clock=FakeClock(datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)),
            ttl=timedelta(hours=24),
            limiter=RecordingRateLimiter(self.limiter),
        )
        self.app: FastAPI = create_app(test_settings)
        override_limits(self.app, self.limiter)
        self.app.dependency_overrides[get_vector_job_service] = lambda: self.service


@pytest.fixture
def env(test_settings: Settings) -> Env:
    return Env(test_settings)


def _body(upload_id: str = UPLOAD_ID) -> dict[str, object]:
    return {"source": {"type": "upload", "upload_id": upload_id}}


async def test_create_returns_202_with_location(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=_body(), headers={"X-Request-Id": "rid-1"})
    assert r.status_code == 202
    body = r.json()
    assert set(body) == OUT_KEYS
    job_id = "job_" + "1".zfill(22)
    assert body["id"] == job_id
    assert body["events_url"] == f"/v1/jobs/{job_id}/events"
    assert (body["type"], body["status"], body["stage"], body["progress"]) == ("vector", "queued", None, 0)
    assert body["created_at"] == "2026-01-01T12:00:00Z"
    assert body["finished_at"] is None
    assert body["result"] is None
    assert body["error"] is None
    assert r.headers["Location"] == f"/v1/jobs/{job_id}"
    assert r.headers["X-Request-Id"] == "rid-1"
    assert env.queue.enqueued == [(job_id, True)]


@pytest.mark.parametrize("upload_id", ["upl_" + "9".zfill(22), "malformed"])
async def test_unknown_or_malformed_upload_is_404(env: Env, client_for: ClientFor, upload_id: str) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=_body(upload_id))
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert env.queue.enqueued == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"source": {"type": "upload", "upload_id": UPLOAD_ID, "sketch_option_id": OPTION_ID}},
        {"source": {"type": "sketch_option", "sketch_option_id": OPTION_ID, "upload_id": UPLOAD_ID}},
        {"source": {"type": "sketch_option"}},
        {"source": {"type": "upload"}},
        {"source": {"type": "nope"}},
    ],
)
async def test_invalid_bodies_are_422(env: Env, client_for: ClientFor, payload: dict[str, object]) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=payload)
    assert r.status_code == 422


async def test_sketch_option_source_is_accepted(env: Env, client_for: ClientFor) -> None:
    body = {"source": {"type": "sketch_option", "sketch_option_id": OPTION_ID}}
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=body)
    assert r.status_code == 202
    job = env.store.jobs[r.json()["id"]]
    assert job.sketch_option_id == OPTION_ID
    assert job.params["source"] == {"type": "sketch_option", "sketch_option_id": OPTION_ID}


async def test_unknown_sketch_option_is_404(env: Env, client_for: ClientFor) -> None:
    body = {"source": {"type": "sketch_option", "sketch_option_id": "opt_" + "9".zfill(22)}}
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=body)
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert env.queue.enqueued == []


async def test_options_are_validated_and_stored(env: Env, client_for: ClientFor) -> None:
    options = {
        "detect_stitching": False,
        "separate_hardware": True,
        "keep_line_weights": True,
        "formats": ["zip", "svg", "pdf"],
    }
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json={**_body(), "options": options})
    assert r.status_code == 202
    assert env.store.jobs[r.json()["id"]].params["options"] == options


async def test_omitted_options_store_the_defaults(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=_body())
    assert r.status_code == 202
    assert env.store.jobs[r.json()["id"]].params["options"] == VectorOptions().to_params()


async def test_partial_options_fill_in_defaults(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json={**_body(), "options": {"formats": ["svg"]}})
    assert r.status_code == 202
    assert (
        env.store.jobs[r.json()["id"]].params["options"]
        == VectorOptions(formats=(ExportFormat.SVG,)).to_params()
    )


@pytest.mark.parametrize(
    "options",
    [
        None,
        {"formats": []},
        {"formats": ["svg", "svg"]},
        {"formats": ["dxf"]},
        {"detect_stitching": "yes"},
        {"separate_hardware": 1},
        {"keep_line_weights": "true"},
        {"outer_line_fill": None},
        {"outer_line_fill": "#FFFFFF"},
        {"unknown": True},
    ],
)
async def test_invalid_options_are_422(env: Env, client_for: ClientFor, options: object) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json={**_body(), "options": options})
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"
    assert env.queue.enqueued == []


async def test_non_json_is_422(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


async def test_create_carries_rate_limit_headers(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, limit=30)
    r = await client_for(env.app).post("/v1/vector-jobs", json=_body())
    assert r.status_code == 202
    assert r.headers["ratelimit-limit"] == "30"
    assert r.headers["ratelimit-remaining"] == "29"


async def test_429_problem_body_and_headers(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, limit=1)
    client = client_for(env.app)
    await client.post("/v1/vector-jobs", json=_body())
    r = await client.post("/v1/vector-jobs", json=_body())
    assert r.status_code == 429
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.headers["retry-after"] == "60"
    assert r.headers["ratelimit-limit"] == "1"
    assert r.headers["ratelimit-remaining"] == "0"
    body = r.json()
    assert body["code"] == "rate_limited"
    assert body["title"] == "Too many vector jobs"
    assert body["status"] == 429
    assert body["detail"] == "You can start 1 vector jobs an hour. Try again in 1 min."
    assert len(env.store.jobs) == 1


async def test_idempotency_key_replay(env: Env, client_for: ClientFor) -> None:
    client = client_for(env.app)
    headers = {"Idempotency-Key": "abc-123"}
    first = await client.post("/v1/vector-jobs", json=_body(), headers=headers)
    second = await client.post("/v1/vector-jobs", json=_body(), headers=headers)
    assert first.status_code == second.status_code == 202
    assert second.json()["id"] == first.json()["id"]
    assert second.headers["location"] == first.headers["location"]
    assert "ratelimit-limit" in first.headers
    assert "ratelimit-limit" not in second.headers
    assert len(env.store.jobs) == 1
    assert env.store.jobs[first.json()["id"]].idempotency_key == "abc-123"


async def test_explicit_defaults_replay_the_same_job(env: Env, client_for: ClientFor) -> None:
    client = client_for(env.app)
    headers = {"Idempotency-Key": "k"}
    first = await client.post("/v1/vector-jobs", json=_body(), headers=headers)
    explicit = {**_body(), "options": {"detect_stitching": True}}
    second = await client.post("/v1/vector-jobs", json=explicit, headers=headers)
    assert second.status_code == 202
    assert second.json()["id"] == first.json()["id"]


async def test_idempotency_key_with_other_body_is_409(env: Env, client_for: ClientFor) -> None:
    client = client_for(env.app)
    headers = {"Idempotency-Key": "k"}
    await client.post("/v1/vector-jobs", json=_body(), headers=headers)
    changed = {**_body(), "options": {"formats": ["svg"]}}
    r = await client.post("/v1/vector-jobs", json=changed, headers=headers)
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "idempotency_conflict"
    assert body["title"] == "Idempotency key reused"
    assert body["status"] == 409
    assert body["detail"] == IDEMPOTENCY_DIFFERENT_REQUEST
    assert body["type"] == "https://flat2vector.app/errors/idempotency_conflict"
    assert len(env.store.jobs) == 1


@pytest.mark.parametrize("key", ["", "k" * 65, "a b", "é"])
async def test_bad_idempotency_key_is_422(env: Env, client_for: ClientFor, key: str) -> None:
    headers = [(b"Idempotency-Key", key.encode("utf-8"))]  # bytes: httpx refuses non-ASCII str values
    r = await client_for(env.app).post("/v1/vector-jobs", json=_body(), headers=headers)
    assert r.status_code == 422
    assert r.json()["errors"][0]["loc"] == ["header", "Idempotency-Key"]
    assert env.store.jobs == {}
    assert env.limiter.hits == []


async def test_64_char_key_is_accepted(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).post("/v1/vector-jobs", json=_body(), headers={"Idempotency-Key": "k" * 64})
    assert r.status_code == 202


CLIENT_ID = "A" * 22


async def test_client_id_header_sets_the_owner(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).post("/v1/vector-jobs", json=_body(), headers={"X-Client-Id": CLIENT_ID})
    assert r.status_code == 202
    assert env.store.jobs[r.json()["id"]].client_id_hash == hash_client_id(CLIENT_ID, TEST_IP_SECRET)


async def test_no_client_id_header_leaves_no_owner(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).post("/v1/vector-jobs", json=_body())
    assert env.store.jobs[r.json()["id"]].client_id_hash is None


@pytest.mark.parametrize("value", ["short", "x" * 65, "a" * 21 + "!"])
async def test_bad_client_id_is_422_and_no_job(env: Env, client_for: ClientFor, value: str) -> None:
    r = await client_for(env.app).post("/v1/vector-jobs", json=_body(), headers={"X-Client-Id": value})
    assert r.status_code == 422
    assert r.json()["errors"][0]["loc"] == ["header", "X-Client-Id"]
    assert env.store.jobs == {}
    assert env.limiter.hits == []


async def test_replay_with_another_client_id_keeps_the_first_owner(env: Env, client_for: ClientFor) -> None:
    c = client_for(env.app)
    key = {"Idempotency-Key": "owner-k"}
    first = await c.post("/v1/vector-jobs", json=_body(), headers={**key, "X-Client-Id": CLIENT_ID})
    second = await c.post("/v1/vector-jobs", json=_body(), headers={**key, "X-Client-Id": "B" * 22})
    assert second.json()["id"] == first.json()["id"]
    assert env.store.jobs[first.json()["id"]].client_id_hash == hash_client_id(CLIENT_ID, TEST_IP_SECRET)
