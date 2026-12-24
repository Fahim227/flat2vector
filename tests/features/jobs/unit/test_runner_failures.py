from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from app.features.jobs.domain import Job, JobType
from app.features.jobs.ports import ProgressCallback
from app.features.jobs.runner import JobRunner
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import DomainError
from tests.fakes import FakeCancelFlags, FakeClock, FakeProgressBus, JobStore, fake_jobs_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)


class XFailed(DomainError):
    code = "x_failed"
    title = "X failed"
    status = 500


class ScriptedRunner(JobRunner):
    def __init__(self, *args: Any, script: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.script = script

    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        return await self.script(progress)  # type: ignore[no-any-return]


class Env:
    def __init__(self, script: Any) -> None:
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
        self.runner = ScriptedRunner(
            fake_jobs_uow_factory(self.store),
            FakeClock(NOW),
            FakeProgressBus(),
            flags=FakeCancelFlags(),
            publish_interval_s=0,
            save_interval_s=0,
            script=script,
        )

    @property
    def job(self) -> Job:
        return self.store.jobs[JOB_ID]


async def test_domain_error_is_logged_with_the_step() -> None:
    async def script(progress: ProgressCallback) -> dict[str, Any]:
        progress("step_a", 10)
        raise XFailed("nope")

    env = Env(script)
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.FAILED
    assert (env.job.stage, env.job.progress) == ("step_a", 10)
    entry = next(e for e in logs if e["event"] == "job_failed")
    assert (entry["code"], entry["stage"], entry["progress"]) == ("x_failed", "step_a", 10)


async def test_unexpected_error_is_logged_with_the_step_and_traceback() -> None:
    async def script(progress: ProgressCallback) -> dict[str, Any]:
        progress("step_a", 10)
        raise RuntimeError("boom")

    env = Env(script)
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    assert env.job.stage == "step_a"
    assert env.job.error is not None
    assert env.job.error.code == "internal_error"
    entry = next(e for e in logs if e["event"] == "job_failed_unexpectedly")
    assert entry["stage"] == "step_a"
    assert isinstance(entry["exc_info"], RuntimeError)


async def test_success_logs_no_failure() -> None:
    async def script(progress: ProgressCallback) -> dict[str, Any]:
        progress("step_a", 10)
        return {"ok": True}

    env = Env(script)
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.SUCCEEDED
    assert not [e for e in logs if str(e["event"]).startswith("job_failed")]
