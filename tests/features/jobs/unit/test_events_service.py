import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import EventType, Job, JobError, JobType, ProgressEvent
from app.features.jobs.ports import ProgressBusUnavailable
from app.features.jobs.service import JobEventsService, JobQueryService
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import NotFound
from tests.fakes import FakeClock, FakeProgressBus, InMemoryStorage, JobStore, fake_jobs_uow_factory
from tests.features.jobs.progress_bus_contract import make_event

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
Stream = AsyncGenerator[ProgressEvent | None]


def _job(status: JobStatus = JobStatus.RUNNING) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    if status is not JobStatus.QUEUED:
        job.transition_to(JobStatus.RUNNING, now=NOW)
        job.report("ink", 5)
    if status is JobStatus.SUCCEEDED:
        job.succeed({"files": {}}, now=NOW)
    if status is JobStatus.FAILED:
        job.fail(JobError("vectorize_failed", "nope"), now=NOW)
    return job


def _progress(seq: int, stage: str = "ink", progress: int = 5) -> ProgressEvent:
    return ProgressEvent(seq, EventType.PROGRESS, JobStatus.RUNNING, stage, progress, stage.title())


def _completed(seq: int) -> ProgressEvent:
    return ProgressEvent(seq, EventType.COMPLETED, JobStatus.SUCCEEDED, "done", 100, None)


class Env:
    def __init__(self, status: JobStatus = JobStatus.RUNNING, *, heartbeat_s: float = 15.0) -> None:
        self.store = JobStore()
        self.store.jobs[JOB_ID] = _job(status)
        self.clock = FakeClock(NOW)
        self.bus = FakeProgressBus()
        queries = JobQueryService(fake_jobs_uow_factory(self.store), InMemoryStorage(), self.clock)
        self.service = JobEventsService(queries, self.bus, heartbeat_s=heartbeat_s)

    async def open(self, last_event_id: str | None = None) -> Stream:
        gen = await self.service.open(JOB_ID, last_event_id)
        assert isinstance(gen, AsyncGenerator)
        return gen

    async def collect(self, last_event_id: str | None = None) -> list[ProgressEvent | None]:
        gen = await self.open(last_event_id)
        items: list[ProgressEvent | None] = []
        async with asyncio.timeout(5):
            async for item in gen:
                items.append(item)
        return items

    def inject(self, ev: ProgressEvent) -> None:
        """Deliver an event with an exact seq to the live subscriber (the bus would assign its own)."""
        self.bus._subs[JOB_ID][0].queue.put_nowait(ev)


async def _next(gen: Stream) -> ProgressEvent | None:
    async with asyncio.timeout(5):
        return await anext(gen)


async def _ends(gen: Stream) -> None:
    async with asyncio.timeout(5):
        with pytest.raises(StopAsyncIteration):
            await anext(gen)


async def test_replays_last_then_live_then_closes_on_terminal() -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(2))
    gen = await env.open()
    assert await _next(gen) == _progress(2)
    await env.bus.publish(JOB_ID, make_event("curves", 60))
    live = await _next(gen)
    assert live is not None
    assert (live.seq, live.stage) == (3, "curves")
    await env.bus.publish(
        JOB_ID, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
    )
    final = await _next(gen)
    assert final is not None
    assert (final.seq, final.type) == (4, EventType.COMPLETED)
    await _ends(gen)
    assert env.bus.active_subscriptions == 0


async def test_terminal_last_is_sent_once_and_closes() -> None:
    env = Env(JobStatus.SUCCEEDED)
    env.bus.seed_last(JOB_ID, _completed(5))
    assert await env.collect() == [_completed(5)]
    assert env.bus.active_subscriptions == 0


async def test_no_last_and_queued_sends_a_snapshot_then_live() -> None:
    env = Env(JobStatus.QUEUED)
    gen = await env.open()
    snap = await _next(gen)
    assert snap is not None
    assert (snap.seq, snap.type, snap.status, snap.stage, snap.progress) == (
        0,
        EventType.PROGRESS,
        JobStatus.QUEUED,
        None,
        0,
    )
    await env.bus.publish(JOB_ID, make_event("preparing", 0))
    live = await _next(gen)
    assert live is not None
    assert live.seq == 1
    await gen.aclose()


async def test_db_terminal_but_last_running_sends_synthesized_terminal() -> None:
    env = Env(JobStatus.FAILED)
    env.bus.seed_last(JOB_ID, _progress(2))
    items = await env.collect()
    assert len(items) == 1
    ev = items[0]
    assert ev is not None
    assert (ev.seq, ev.type, ev.status, ev.message) == (0, EventType.FAILED, JobStatus.FAILED, "nope")


async def test_db_terminal_and_no_last_sends_synthesized_terminal() -> None:
    env = Env(JobStatus.SUCCEEDED)
    items = await env.collect()
    assert [(i.seq, i.type) for i in items if i] == [(0, EventType.COMPLETED)]


async def test_last_event_id_at_or_after_last_seq_is_not_resent() -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(3))
    gen = await env.open("3")
    task = asyncio.ensure_future(_next(gen))
    await asyncio.sleep(0.05)
    assert not task.done()  # nothing replayed
    await env.bus.publish(JOB_ID, make_event("curves", 60))
    nxt = await task
    assert nxt is not None
    assert nxt.seq == 4
    await gen.aclose()


async def test_last_event_id_below_last_seq_replays_last() -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(3))
    gen = await env.open("2")
    assert await _next(gen) == _progress(3)
    await gen.aclose()


async def test_terminal_last_is_always_resent() -> None:
    env = Env(JobStatus.SUCCEEDED)
    env.bus.seed_last(JOB_ID, _completed(5))
    assert await env.collect("5") == [_completed(5)]
    assert await env.collect("99") == [_completed(5)]


async def test_duplicate_and_older_live_events_are_dropped() -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(3))
    gen = await env.open()
    assert await _next(gen) == _progress(3)
    env.inject(_progress(3))
    env.inject(_progress(2, "ink", 1))
    env.inject(_progress(4, "curves", 60))
    assert await _next(gen) == _progress(4, "curves", 60)
    await gen.aclose()


async def test_publish_between_subscribe_and_last_arrives_once() -> None:
    env = Env()

    async def publish_early(job_id: str) -> None:
        await env.bus.publish(job_id, make_event("ink", 5))

    env.bus.on_subscribe = publish_early
    gen = await env.open()
    first = await _next(gen)
    assert first is not None
    assert first.seq == 1
    await env.bus.publish(
        JOB_ID, make_event("done", 100, type=EventType.COMPLETED, status=JobStatus.SUCCEEDED)
    )
    rest: list[ProgressEvent | None] = []
    async with asyncio.timeout(5):
        async for item in gen:
            rest.append(item)
    assert [ev.seq for ev in rest if ev] == [2]  # seq 1 was not repeated


async def test_heartbeat_yields_none_while_running() -> None:
    env = Env(heartbeat_s=0.05)
    env.bus.seed_last(JOB_ID, _progress(1))
    gen = await env.open()
    assert await _next(gen) == _progress(1)
    assert await _next(gen) is None
    assert await _next(gen) is None
    await gen.aclose()
    assert env.bus.active_subscriptions == 0


async def test_heartbeat_with_job_now_terminal_sends_synthesized_terminal() -> None:
    env = Env(heartbeat_s=0.05)
    env.bus.seed_last(JOB_ID, _progress(1))
    gen = await env.open()
    assert await _next(gen) == _progress(1)
    env.store.jobs[JOB_ID].succeed({"files": {}}, now=NOW)  # the terminal publish was lost
    ev = await _next(gen)
    assert ev is not None
    assert (ev.seq, ev.type, ev.status) == (0, EventType.COMPLETED, JobStatus.SUCCEEDED)
    await _ends(gen)
    assert env.bus.active_subscriptions == 0


async def test_job_expiring_mid_stream_ends_the_stream() -> None:
    env = Env(heartbeat_s=0.05)
    env.bus.seed_last(JOB_ID, _progress(1))
    gen = await env.open()
    await _next(gen)
    env.clock.set(NOW + timedelta(hours=24))
    await _ends(gen)
    assert env.bus.active_subscriptions == 0


async def test_heartbeat_db_error_keeps_the_stream_open() -> None:
    env = Env(heartbeat_s=0.05)
    env.bus.seed_last(JOB_ID, _progress(1))
    gen = await env.open()
    await _next(gen)
    env.store.fail_commit = None

    async def broken(*_a: object, **_k: object) -> Job:
        raise RuntimeError("db down")

    env.service._queries.get = broken  # type: ignore[method-assign]
    assert await _next(gen) is None
    await gen.aclose()


async def test_subscribe_failure_sends_a_db_snapshot_then_ends() -> None:
    env = Env()
    env.bus.fail_subscribe = ProgressBusUnavailable("redis down")
    items = await env.collect()
    assert [(i.seq, i.status, i.stage) for i in items if i] == [(0, JobStatus.RUNNING, "ink")]


async def test_last_failure_sends_a_db_snapshot_then_ends() -> None:
    env = Env()
    env.bus.fail_last = ProgressBusUnavailable("redis down")
    items = await env.collect()
    assert len(items) == 1
    assert env.bus.active_subscriptions == 0


async def test_bus_failure_mid_stream_ends_without_a_snapshot() -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(2))
    gen = await env.open()
    assert await _next(gen) == _progress(2)
    env.bus.break_subscriptions(JOB_ID, ProgressBusUnavailable("dropped"))
    await _ends(gen)
    assert env.bus.active_subscriptions == 0


@pytest.mark.parametrize("value", ["", "abc", "-1", "1.5", " 3", "9" * 19])
async def test_invalid_last_event_id_is_ignored(value: str) -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(3))
    gen = await env.open(value)
    assert await _next(gen) == _progress(3)
    await gen.aclose()


@pytest.mark.parametrize("job_id", ["malformed", "job_" + "9".zfill(22)])
async def test_open_raises_not_found_for_malformed_or_unknown(job_id: str) -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.service.open(job_id, None)


async def test_open_raises_not_found_for_an_expired_job() -> None:
    env = Env()
    env.clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound):
        await env.service.open(JOB_ID, None)


async def test_early_aclose_releases_the_subscription() -> None:
    env = Env()
    env.bus.seed_last(JOB_ID, _progress(2))
    gen = await env.open()
    await _next(gen)
    assert env.bus.active_subscriptions == 1
    await gen.aclose()
    assert env.bus.active_subscriptions == 0
