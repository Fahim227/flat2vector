import asyncio
import time
from datetime import UTC, datetime, timedelta

from app.features.jobs.domain import EventType, Job, JobType
from app.features.jobs.progress import ProgressReporter
from app.features.jobs.state_machine import JobStatus
from tests.fakes import FakeProgressBus, JobStore, fake_jobs_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
MESSAGES = {"preparing": "Preparing", "ink": "Ink", "curves": "Curves", "done": "Done"}


def _running_job() -> Job:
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
    job.report("preparing", 0)
    return job


class Env:
    def __init__(
        self,
        *,
        publish_interval_s: float = 0.05,
        save_interval_s: float = 0.2,
        stored_status: JobStatus = JobStatus.RUNNING,
    ) -> None:
        self.bus = FakeProgressBus()
        self.store = JobStore()
        job = _running_job()
        self.store.jobs[job.id] = job
        self.store.jobs[job.id].status = stored_status
        self.publish_times: list[float] = []
        self.bus.on_publish = lambda _jid, _ev: self.publish_times.append(time.monotonic())
        self.reporter = ProgressReporter(
            job,
            bus=self.bus,
            uow=fake_jobs_uow_factory(self.store),
            messages=MESSAGES,
            publish_interval_s=publish_interval_s,
            save_interval_s=save_interval_s,
        )

    @property
    def published(self) -> list[tuple[str | None, int]]:
        return [(ev.stage, ev.progress) for ev in self.bus.events_for(JOB_ID)]


async def test_distinct_stages_are_all_published_in_order() -> None:
    env = Env()
    async with asyncio.timeout(5):
        env.reporter.start()
        for stage, pct in (("ink", 5), ("curves", 60), ("done", 100)):
            env.reporter.callback(stage, pct)
        await env.reporter.close()
    events = env.bus.events_for(JOB_ID)
    assert [(e.stage, e.progress) for e in events] == [
        ("preparing", 0),
        ("ink", 5),
        ("curves", 60),
        ("done", 100),
    ]
    assert [e.seq for e in events] == [1, 2, 3, 4]
    assert [e.message for e in events] == ["Preparing", "Ink", "Curves", "Done"]
    assert all(e.type is EventType.PROGRESS and e.status is JobStatus.RUNNING for e in events)


async def test_rapid_same_stage_reports_coalesce() -> None:
    env = Env()
    async with asyncio.timeout(5):
        env.reporter.start()
        await asyncio.sleep(0.01)  # the initial event goes out immediately
        for pct in range(1, 21):
            env.reporter.callback("ink", pct)
        await env.reporter.close()
    published = env.published
    assert len(published) < 20
    assert published[0] == ("preparing", 0)
    assert published[-1] == ("ink", 20)


async def test_publishes_are_spaced_by_the_interval_before_close() -> None:
    env = Env(publish_interval_s=0.05)
    async with asyncio.timeout(5):
        env.reporter.start()
        for stage, pct in (("ink", 5), ("curves", 60), ("done", 100)):
            env.reporter.callback(stage, pct)
        await asyncio.sleep(0.4)
        assert len(env.publish_times) == 4  # all out before close
        gaps = [b - a for a, b in zip(env.publish_times, env.publish_times[1:], strict=False)]
        assert all(gap >= 0.045 for gap in gaps), gaps
        await env.reporter.close()


async def test_saves_are_throttled_and_the_latest_state_is_saved() -> None:
    env = Env(publish_interval_s=0.0, save_interval_s=0.2)
    async with asyncio.timeout(5):
        env.reporter.start()
        started = time.monotonic()
        for pct in range(1, 31):
            env.reporter.callback("ink", pct)
            await asyncio.sleep(0.01)
        elapsed = time.monotonic() - started
        await asyncio.sleep(0.4)  # trailing edge
        saved_while_running = env.store.committed
        await env.reporter.close()
    assert 1 <= saved_while_running <= int(elapsed / 0.2) + 3
    stored = env.store.jobs[JOB_ID]
    assert (stored.stage, stored.progress) == ("ink", 30)
    assert stored.status is JobStatus.RUNNING
    assert env.store.committed == saved_while_running  # close() does no final save


async def test_save_is_skipped_when_the_stored_job_is_not_running() -> None:
    env = Env(stored_status=JobStatus.CANCELED)
    async with asyncio.timeout(5):
        env.reporter.start()
        env.reporter.callback("ink", 5)
        await asyncio.sleep(0.15)
        await env.reporter.close()
    stored = env.store.jobs[JOB_ID]
    assert stored.status is JobStatus.CANCELED
    assert (stored.stage, stored.progress) == ("preparing", 0)
    assert env.store.committed == 0


async def test_publish_and_save_failures_do_not_raise() -> None:
    env = Env()
    env.bus.fail_publish = RuntimeError("redis down")
    env.store.fail_commit = RuntimeError("db down")
    async with asyncio.timeout(5):
        env.reporter.start()
        env.reporter.callback("ink", 5)
        env.reporter.callback("curves", 60)
        await asyncio.sleep(0.15)
        await env.reporter.close()
    assert env.bus.published == []


async def test_close_flushes_pending_events_without_the_rate_limit() -> None:
    env = Env(publish_interval_s=60.0)
    async with asyncio.timeout(5):
        env.reporter.start()
        await asyncio.sleep(0.02)
        assert env.published == [("preparing", 0)]
        env.reporter.callback("ink", 5)
        env.reporter.callback("curves", 60)
        await env.reporter.close()
    assert env.published == [("preparing", 0), ("ink", 5), ("curves", 60)]


async def test_close_is_idempotent_and_late_callbacks_are_ignored() -> None:
    env = Env()
    async with asyncio.timeout(5):
        env.reporter.start()
        await env.reporter.close()
        await env.reporter.close()
        env.reporter.callback("ink", 5)
        await asyncio.sleep(0.1)
    assert env.published == [("preparing", 0)]


async def test_callback_from_a_worker_thread_is_delivered() -> None:
    env = Env()
    async with asyncio.timeout(5):
        env.reporter.start()
        await asyncio.to_thread(env.reporter.callback, "ink", 5)
        await env.reporter.close()
    assert env.published == [("preparing", 0), ("ink", 5)]


async def test_published_progress_never_goes_down() -> None:
    env = Env()
    async with asyncio.timeout(5):
        env.reporter.start()
        env.reporter.callback("curves", 60)
        env.reporter.callback("ink", 10)
        await env.reporter.close()
    progresses = [p for _, p in env.published]
    assert progresses == sorted(progresses)
    assert env.published[-1] == ("ink", 60)


async def test_initial_event_keeps_retained_progress() -> None:
    env = Env()
    job = _running_job()
    job.report("curves", 60)
    job.report("preparing", 0)
    reporter = ProgressReporter(
        job,
        bus=env.bus,
        uow=fake_jobs_uow_factory(env.store),
        messages=MESSAGES,
        publish_interval_s=0.0,
        save_interval_s=0.0,
    )
    async with asyncio.timeout(5):
        reporter.start()
        await reporter.close()
    assert env.published == [("preparing", 60)]
