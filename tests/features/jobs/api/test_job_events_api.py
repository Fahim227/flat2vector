import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_job_events_service
from app.features.jobs.domain import EventType, Job, JobType, ProgressEvent
from app.features.jobs.service import JobEventsService, JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.main import create_app
from app.shared.config import Settings
from tests.fakes import (
    FakeClock,
    FakeProgressBus,
    FakeRateLimiter,
    InMemoryStorage,
    JobStore,
    fake_jobs_uow_factory,
    override_limits,
)
from tests.features.jobs.progress_bus_contract import make_event

ClientFor = Callable[..., httpx.AsyncClient]
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
URL = f"/v1/jobs/{JOB_ID}/events"


def _job(status: JobStatus) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.report("ink", 5)
    if status is JobStatus.SUCCEEDED:
        job.succeed({"files": {}}, now=NOW)
    return job


def _completed(seq: int) -> ProgressEvent:
    return ProgressEvent(seq, EventType.COMPLETED, JobStatus.SUCCEEDED, "done", 100, None)


class Env:
    def __init__(
        self, test_settings: Settings, status: JobStatus, heartbeat_s: float = 15.0, limit: int = 1000
    ) -> None:
        self.store = JobStore()
        self.store.jobs[JOB_ID] = _job(status)
        self.bus = FakeProgressBus()
        queries = JobQueryService(fake_jobs_uow_factory(self.store), InMemoryStorage(), FakeClock(NOW))
        service = JobEventsService(queries, self.bus, heartbeat_s=heartbeat_s)
        self.app: FastAPI = create_app(test_settings)
        self.app.dependency_overrides[get_job_events_service] = lambda: service
        override_limits(self.app, FakeRateLimiter(limit=limit))


def _frames(text: str) -> list[str]:
    return [f for f in text.split("\n\n") if f]


def _data(frame: str) -> dict[str, object]:
    line = next(line for line in frame.split("\n") if line.startswith("data: "))
    result: dict[str, object] = json.loads(line[len("data: ") :])
    return result


async def test_terminal_replay_exact_body_and_headers(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, JobStatus.SUCCEEDED)
    env.bus.seed_last(JOB_ID, _completed(3))
    async with client_for(env.app) as c:
        r = await c.get(URL, headers={"X-Request-Id": "rid-9"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["x-accel-buffering"] == "no"
    assert r.headers["x-request-id"] == "rid-9"
    assert r.text == (
        "id: 3\nevent: completed\n"
        'data: {"seq":3,"type":"completed","status":"succeeded","stage":"done","progress":100,'
        f'"message":null,"job_url":"/v1/jobs/{JOB_ID}"}}\n\n'
    )


async def test_running_job_streams_frames_in_order_until_completed(
    test_settings: Settings, client_for: ClientFor
) -> None:
    env = Env(test_settings, JobStatus.RUNNING)

    async def publish_all(job_id: str) -> None:
        await env.bus.publish(job_id, make_event("preparing", 0, message="Preparing"))
        await env.bus.publish(job_id, make_event("ink", 5, message="Ink"))
        await env.bus.publish(
            job_id, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
        )

    env.bus.on_subscribe = publish_all
    async with asyncio.timeout(5), client_for(env.app) as c:
        r = await c.get(URL)
    frames = _frames(r.text)
    # the early events are replayed through `last` (the terminal one), so exactly one frame is sent
    assert len(frames) == 1
    assert frames[0].startswith("id: 3\nevent: completed\n")


async def test_live_frames_arrive_in_order(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, JobStatus.RUNNING)

    async def publish_later() -> None:
        await asyncio.sleep(0.05)
        await env.bus.publish(JOB_ID, make_event("ink", 5, message="Ink"))
        await env.bus.publish(JOB_ID, make_event("curves", 60, message="Curves"))
        await env.bus.publish(
            JOB_ID, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
        )

    task = asyncio.create_task(publish_later())
    async with asyncio.timeout(5), client_for(env.app) as c:
        r = await c.get(URL)
    await task
    frames = _frames(r.text)
    assert [f.split("\n")[0] for f in frames] == ["id: 0", "id: 1", "id: 2", "id: 3"]
    assert [f.split("\n")[1] for f in frames] == [
        "event: progress",
        "event: progress",
        "event: progress",
        "event: completed",
    ]
    assert [_data(f)["stage"] for f in frames] == ["ink", "ink", "curves", "done"]


async def test_heartbeat_frame_is_a_comment(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, JobStatus.RUNNING, heartbeat_s=0.05)

    async def finish_later() -> None:
        await asyncio.sleep(0.3)
        await env.bus.publish(
            JOB_ID, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
        )

    task = asyncio.create_task(finish_later())
    async with asyncio.timeout(5), client_for(env.app) as c:
        r = await c.get(URL)
    await task
    assert ": ping\n\n" in r.text
    assert _frames(r.text)[-1].startswith("id: 1\nevent: completed")


async def test_last_event_id_header_is_honoured(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, JobStatus.RUNNING)
    env.bus.seed_last(JOB_ID, ProgressEvent(3, EventType.PROGRESS, JobStatus.RUNNING, "ink", 5, "Ink"))

    async def finish_later() -> None:
        await asyncio.sleep(0.05)
        await env.bus.publish(
            JOB_ID, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
        )

    task = asyncio.create_task(finish_later())
    async with asyncio.timeout(5), client_for(env.app) as c:
        r = await c.get(URL, headers={"Last-Event-ID": "3"})
    await task
    frames = _frames(r.text)
    assert [f.split("\n")[0] for f in frames] == ["id: 4"]  # id 3 is not resent


@pytest.mark.parametrize("job_id", ["job_" + "9".zfill(22), "malformed"])
async def test_unknown_or_malformed_id_is_404_problem(
    test_settings: Settings, client_for: ClientFor, job_id: str
) -> None:
    env = Env(test_settings, JobStatus.RUNNING)
    async with client_for(env.app) as c:
        r = await c.get(f"/v1/jobs/{job_id}/events")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["code"] == "not_found"
    assert env.bus.active_subscriptions == 0


async def test_cors_header_is_present(test_settings: Settings, client_for: ClientFor) -> None:
    env = Env(test_settings, JobStatus.SUCCEEDED)
    env.bus.seed_last(JOB_ID, _completed(1))
    async with client_for(env.app) as c:
        r = await c.get(URL, headers={"Origin": "http://allowed.test"})
    assert r.headers["access-control-allow-origin"] == "http://allowed.test"


async def test_events_second_read_is_429_when_limit_is_one(
    test_settings: Settings, client_for: ClientFor
) -> None:
    env = Env(test_settings, JobStatus.SUCCEEDED, limit=1)
    env.bus.seed_last(JOB_ID, _completed(3))
    client = client_for(env.app)
    first = await client.get(URL)
    assert first.status_code == 200
    assert first.headers["ratelimit-limit"] == "1"
    r = await client.get(URL)
    assert r.status_code == 429
    assert r.json()["detail"] == "You can make 1 requests a minute. Try again in 1 min."
