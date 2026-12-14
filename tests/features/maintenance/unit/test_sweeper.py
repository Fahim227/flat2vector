from datetime import UTC, datetime, timedelta

from app.features.jobs.domain import EventType, Job, JobType
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import JobStopNotifier
from app.features.maintenance.domain import WORKER_TIMEOUT
from app.features.maintenance.service import StuckJobSweeper
from tests.fakes import (
    FakeCancelFlags,
    FakeClock,
    FakeProgressBus,
    JobStore,
    RecordingStopHook,
    fake_jobs_uow_factory,
)

T = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _running(n: int, job_type: JobType, started_ago_s: float) -> Job:
    job = Job.new(
        id="job_" + str(n).zfill(22),
        type=job_type,
        upload_id="u",
        params={},
        client_ip_hash="h",
        now=T - timedelta(days=1),
        ttl=timedelta(days=3),
    )
    job.status = JobStatus.RUNNING
    job.started_at = T - timedelta(seconds=started_ago_s)
    return job


class Env:
    def __init__(self, jobs: list[Job], batch_size: int = 200) -> None:
        self.store = JobStore()
        for j in jobs:
            self.store.jobs[j.id] = j
        self.flags = FakeCancelFlags()
        self.bus = FakeProgressBus()
        self.hook = RecordingStopHook()
        self.sweeper = StuckJobSweeper(
            fake_jobs_uow_factory(self.store),
            JobStopNotifier(self.flags, self.bus, [self.hook]),
            FakeClock(T),
            batch_size=batch_size,
        )


async def test_vector_boundary() -> None:
    at = _running(1, JobType.VECTOR, 240)
    over = _running(2, JobType.VECTOR, 240.001)
    env = Env([at, over])
    assert await env.sweeper.run() == [over.id]
    assert env.store.jobs[at.id].status is JobStatus.RUNNING


async def test_sketch_boundary() -> None:
    at = _running(1, JobType.SKETCH, 660)
    over = _running(2, JobType.SKETCH, 661)
    env = Env([at, over])
    assert await env.sweeper.run() == [over.id]


async def test_queued_jobs_are_never_swept() -> None:
    job = _running(1, JobType.VECTOR, 10_000)
    job.status = JobStatus.QUEUED
    env = Env([job])
    assert await env.sweeper.run() == []
    assert env.store.jobs[job.id].status is JobStatus.QUEUED


async def test_swept_job_state_and_notifications() -> None:
    job = _running(1, JobType.VECTOR, 500)
    env = Env([job])
    await env.sweeper.run()
    stored = env.store.jobs[job.id]
    assert stored.status is JobStatus.FAILED
    assert stored.error == WORKER_TIMEOUT
    assert stored.finished_at == T
    assert env.flags.flags == {job.id}
    events = env.bus.events_for(job.id)
    assert [e.type for e in events] == [EventType.FAILED]
    assert events[0].message == WORKER_TIMEOUT.detail
    assert env.hook.calls == [(job.id, True)]


async def test_batches_cover_everything_oldest_first() -> None:
    jobs = [_running(i, JobType.VECTOR, 1000 - i) for i in range(1, 6)]  # 1 is the oldest
    env = Env(jobs, batch_size=2)
    assert await env.sweeper.run() == [j.id for j in jobs]


async def test_nothing_stuck() -> None:
    env = Env([_running(1, JobType.VECTOR, 5)])
    assert await env.sweeper.run() == []


async def test_a_late_runner_cannot_finish_a_swept_job() -> None:
    from tests.features.jobs.unit.test_runner_cancel import ScriptedRunner

    job = _running(1, JobType.VECTOR, 500)
    env = Env([job])
    await env.sweeper.run()
    runner = ScriptedRunner(
        fake_jobs_uow_factory(env.store), FakeClock(T), env.bus, flags=env.flags, cancel_poll_s=0.01
    )
    published = len(env.bus.published)
    final, stored = await runner._finish(job.id, {"files": {}}, None)
    assert (final, stored) == (None, JobStatus.FAILED)
    assert len(env.bus.published) == published
