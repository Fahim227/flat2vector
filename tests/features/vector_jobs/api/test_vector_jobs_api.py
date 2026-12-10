from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_vector_job_service
from app.features.vector_jobs.domain import SourceImage
from app.features.vector_jobs.service import VectorJobService
from app.main import create_app
from app.shared.config import Settings
from tests.fakes import FakeClock, FakeIds, FakeJobQueue, FakeSourceResolver, JobStore, fake_jobs_uow_factory

ClientFor = Callable[..., httpx.AsyncClient]
UPLOAD_ID = "upl_" + "1".zfill(22)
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
    def __init__(self, test_settings: Settings) -> None:
        self.store = JobStore()
        self.queue = FakeJobQueue(self.store)
        self.service = VectorJobService(
            uow=fake_jobs_uow_factory(self.store),
            resolver=FakeSourceResolver({UPLOAD_ID: SourceImage(UPLOAD_ID, "uploads/x/original.jpg")}),
            queue=self.queue,
            ids=FakeIds(),
            clock=FakeClock(datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)),
            ttl=timedelta(hours=24),
        )
        self.app: FastAPI = create_app(test_settings)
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
        {"source": {"type": "sketch_option", "sketch_option_id": "x"}},
        {"source": {"type": "upload", "upload_id": UPLOAD_ID}, "options": {}},
    ],
)
async def test_invalid_bodies_are_422(env: Env, client_for: ClientFor, payload: dict[str, object]) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", json=payload)
    assert r.status_code == 422


async def test_non_json_is_422(env: Env, client_for: ClientFor) -> None:
    async with client_for(env.app) as c:
        r = await c.post("/v1/vector-jobs", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422
