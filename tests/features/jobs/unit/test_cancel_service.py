from datetime import UTC, datetime, timedelta

import pytest
import structlog

from app.features.jobs.domain import CANCEL_NOT_ALLOWED, EventType, Job, JobError, JobType
from app.features.jobs.service import JobCancelService
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import JobStopNotifier
from app.shared.errors import InvalidState, NotFound
from tests.fakes import (
    FakeCancelFlags,
    FakeClock,
    FakeJobQueue,
    FakeProgressBus,
    JobStore,
    RecordingStopHook,
    fake_jobs_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)


def _job(status: JobStatus = JobStatus.QUEUED, *, ttl: timedelta = timedelta(hours=24)) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=ttl,
    )
    job.status = status
    if status is JobStatus.FAILED:
        job.error = JobError("vectorize_failed", "x")
    return job


class Env:
    def __init__(self, job: Job | None = None) -> None:
        self.store = JobStore()
        if job is not None:
            self.store.jobs[job.id] = job
        self.queue = FakeJobQueue(self.store)
        self.flags = FakeCancelFlags()
        self.bus = FakeProgressBus()
        self.hook = RecordingStopHook()
        self.clock = FakeClock(NOW + timedelta(seconds=5))
        self.service = JobCancelService(
            fake_jobs_uow_factory(self.store),
            self.queue,
            JobStopNotifier(self.flags, self.bus, [self.hook]),
            self.clock,
        )


async def test_cancel_queued_job() -> None:
    env = Env(_job())
    job = await env.service.cancel(JOB_ID)
    assert job.status is JobStatus.CANCELED
    assert job.finished_at == NOW + timedelta(seconds=5)
    assert env.store.jobs[JOB_ID].status is JobStatus.CANCELED
    assert env.flags.flags == {JOB_ID}
    assert [e.type for e in env.bus.events_for(JOB_ID)] == [EventType.CANCELED]
    assert env.queue.revoked == [JOB_ID]
    assert env.hook.calls == [(JOB_ID, False)]


async def test_cancel_running_job_does_not_revoke() -> None:
    env = Env(_job(JobStatus.RUNNING))
    job = await env.service.cancel(JOB_ID)
    assert job.status is JobStatus.CANCELED
    assert env.flags.flags == {JOB_ID}
    assert [e.type for e in env.bus.events_for(JOB_ID)] == [EventType.CANCELED]
    assert env.queue.revoked == []
    assert env.hook.calls == [(JOB_ID, True)]


@pytest.mark.parametrize("status", [JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELED])
async def test_cancel_of_a_finished_job_is_invalid_state(status: JobStatus) -> None:
    env = Env(_job(status))
    with pytest.raises(InvalidState) as caught:
        await env.service.cancel(JOB_ID)
    assert caught.value.message == CANCEL_NOT_ALLOWED
    assert env.store.jobs[JOB_ID].status is status
    assert env.bus.published == []
    assert env.flags.set_calls == []
    assert env.queue.revoked == []
    assert env.hook.calls == []


async def test_cancel_malformed_unknown_and_expired_are_not_found() -> None:
    env = Env(_job(ttl=timedelta(seconds=1)))
    for job_id in ("nope", "job_" + "2".zfill(22)):
        with pytest.raises(NotFound):
            await env.service.cancel(job_id)
    with pytest.raises(NotFound):  # NOW + 5 s is past the 1 s expiry
        await env.service.cancel(JOB_ID)
    assert env.store.jobs[JOB_ID].status is JobStatus.QUEUED


async def test_side_effect_failures_are_logged_and_the_canceled_job_is_returned() -> None:
    env = Env(_job())
    env.queue.revoke_error = RuntimeError("broker down")
    env.bus.fail_publish = ConnectionError("redis down")
    env.hook.error = RuntimeError("settle failed")
    with structlog.testing.capture_logs() as logs:
        job = await env.service.cancel(JOB_ID)
    assert job.status is JobStatus.CANCELED
    assert env.store.jobs[JOB_ID].status is JobStatus.CANCELED
    events = {entry["event"] for entry in logs}
    assert {
        "job_revoke_failed",
        "progress_publish_failed",
        "job_stopped_hook_failed",
        "job_canceled",
    } <= events
