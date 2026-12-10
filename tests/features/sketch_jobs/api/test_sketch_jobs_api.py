from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_sketch_job_service, get_sketch_option_service
from app.features.jobs.domain import Job, JobType
from app.features.sketch_jobs.domain import PhotoSource, SketchOption, SketchStyle
from app.features.sketch_jobs.service import SketchJobService, SketchOptionQueryService
from app.main import create_app
from app.shared.config import Settings
from tests.fakes import (
    FakeClock,
    FakeIds,
    FakeJobQueue,
    FakePhotoResolver,
    InMemoryStorage,
    JobStore,
    fake_sketch_uow_factory,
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
    def __init__(self, test_settings: Settings, ai_enabled: bool = True) -> None:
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
        )
        self.options = SketchOptionQueryService(uow, InMemoryStorage(), self.clock)
        self.app: FastAPI = create_app(test_settings)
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
