import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from app.features.jobs.domain import EventType, Job, JobType, ProgressEvent
from app.features.jobs.ports import ProgressCallback
from app.features.jobs.runner import JobRunner
from app.features.jobs.state_machine import JobStatus
from tests.fakes import FakeCancelFlags, FakeClock, FakeProgressBus, JobStore, fake_jobs_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)


class ScriptedRunner(JobRunner):
    def __init__(
        self, *args: Any, script: Any = None, discard_error: Exception | None = None, **kw: Any
    ) -> None:
        super().__init__(*args, **kw)
        self.script = script
        self.discard_error = discard_error
        self.discarded: list[str] = []

    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        if self.script is not None:
            return await self.script(self, job, progress)  # type: ignore[no-any-return]
        return {"ok": True}

    async def discard(self, job: Job) -> None:
        self.discarded.append(job.id)
        if self.discard_error is not None:
            raise self.discard_error


class Env:
    def __init__(self, script: Any = None, discard_error: Exception | None = None) -> None:
        job = Job.new(
            id=JOB_ID,
            type=JobType.VECTOR,
            upload_id="u",
            params={},
            client_ip_hash="h",
            now=NOW,
            ttl=timedelta(hours=1),
        )
        self.store = JobStore()
        self.store.jobs[JOB_ID] = job
        self.flags = FakeCancelFlags()
        self.bus = FakeProgressBus()
        self.runner = ScriptedRunner(
            fake_jobs_uow_factory(self.store),
            FakeClock(NOW),
            self.bus,
            flags=self.flags,
            cancel_poll_s=0.005,
            publish_interval_s=0,
            save_interval_s=0,
            script=script,
            discard_error=discard_error,
        )

    @property
    def job(self) -> Job:
        return self.store.jobs[JOB_ID]

    @property
    def events(self) -> list[ProgressEvent]:
        return self.bus.events_for(JOB_ID)

    def cancel_in_db(self) -> None:
        self.job.transition_to(JobStatus.CANCELED, now=NOW)
        self.flags.flags.add(JOB_ID)


async def test_flag_set_before_checkpoint_raises_and_discards() -> None:
    env = Env()

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        env.cancel_in_db()
        await runner.checkpoint(job)
        raise AssertionError("not reached")

    env.runner.script = script
    await env.runner.run(JOB_ID)
    assert env.runner.discarded == [JOB_ID]
    assert env.job.status is JobStatus.CANCELED
    assert [e.type for e in env.events if e.is_terminal] == []  # the canceller published it, not the runner


async def test_flag_seen_while_execute_reports_progress_raises_in_the_callback() -> None:
    env = Env()
    reached: list[int] = []

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        progress("ink", 1)
        reached.append(1)
        env.cancel_in_db()
        for pct in range(2, 100):
            await asyncio.sleep(0.01)
            progress("ink", pct)  # raises JobCanceled once the watch has polled the flag
            reached.append(pct)
        raise AssertionError("never stopped")

    env.runner.script = script
    await env.runner.run(JOB_ID)
    assert reached and reached[-1] < 99
    assert env.runner.discarded == [JOB_ID]
    assert env.job.status is JobStatus.CANCELED


async def test_flag_without_a_terminal_status_is_acknowledged_as_canceled() -> None:
    env = Env()

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        env.flags.flags.add(JOB_ID)  # DB still running
        await runner.checkpoint(job)
        raise AssertionError("not reached")

    env.runner.script = script
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.CANCELED
    assert any(entry["event"] == "cancel_flag_without_status" for entry in logs)
    assert [e.type for e in env.events if e.is_terminal] == [EventType.CANCELED]


async def test_execute_succeeds_after_the_job_was_canceled_in_the_db() -> None:
    env = Env()

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        env.job.transition_to(JobStatus.CANCELED, now=NOW)  # no flag: Redis down during the cancel
        return {"files": {}}

    env.runner.script = script
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.CANCELED
    assert env.runner.discarded == [JOB_ID]
    assert not any(e.is_terminal for e in env.events)


async def test_execute_succeeds_after_the_job_was_swept() -> None:
    env = Env()

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        env.job.status = JobStatus.FAILED
        return {}

    env.runner.script = script
    await env.runner.run(JOB_ID)
    assert env.runner.discarded == [JOB_ID]
    assert env.job.status is JobStatus.FAILED


async def test_a_duplicate_run_of_a_succeeded_job_never_discards() -> None:
    env = Env()

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        env.job.status = JobStatus.SUCCEEDED  # another run finished it first
        return {}

    env.runner.script = script
    await env.runner.run(JOB_ID)
    assert env.runner.discarded == []


async def test_a_raising_discard_is_logged_and_run_returns() -> None:
    env = Env(discard_error=RuntimeError("store down"))

    async def script(runner: JobRunner, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        env.cancel_in_db()
        await runner.checkpoint(job)
        return {}

    env.runner.script = script
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    assert any(entry["event"] == "job_discard_failed" for entry in logs)


async def test_the_watch_is_closed_after_run() -> None:
    before = asyncio.all_tasks()
    env = Env()
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.SUCCEEDED
    assert asyncio.all_tasks() == before
