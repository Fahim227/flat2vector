from datetime import UTC, datetime, timedelta

from app.features.jobs.domain import EventType, Job, JobError, JobType, ProgressEvent
from app.features.jobs.state_machine import JobStatus
from app.features.vector_jobs.domain import (
    SourceImage,
    VectorizeFailed,
    VectorizeTimeout,
    VectorOptions,
    VectorOutput,
)
from app.features.vector_jobs.runner import VectorJobRunner
from tests.fakes import (
    FakeClock,
    FakeProgressBus,
    FakeSourceResolver,
    FakeVectorizer,
    InMemoryStorage,
    JobStore,
    fake_jobs_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
UPLOAD_ID = "upl_" + "1".zfill(22)
SOURCE_KEY = f"uploads/{UPLOAD_ID}/original.jpg"
OUTPUT = VectorOutput(svg="<svg>é</svg>", layers={"garments": 2, "zippers": 1}, accuracy=None)


def _job(status: JobStatus = JobStatus.QUEUED, attempts: int = 0) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id=UPLOAD_ID,
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    job.status = status
    job.attempts = attempts
    return job


class Env:
    def __init__(
        self,
        job: Job | None = None,
        vectorizer: FakeVectorizer | None = None,
        *,
        with_source: bool = True,
        with_object: bool = True,
    ) -> None:
        self.store = JobStore()
        if job is not None:
            self.store.jobs[job.id] = job
        self.storage = InMemoryStorage()
        if with_object:
            self.storage.objects[SOURCE_KEY] = (b"JPEGDATA", "image/jpeg")
        self.vectorizer = vectorizer or FakeVectorizer(OUTPUT)
        self.clock = FakeClock(NOW)
        self.bus = FakeProgressBus()
        self.runner = VectorJobRunner(
            uow=fake_jobs_uow_factory(self.store),
            clock=self.clock,
            bus=self.bus,
            publish_interval_s=0,
            save_interval_s=0,
            resolver=FakeSourceResolver(
                {UPLOAD_ID: SourceImage(UPLOAD_ID, SOURCE_KEY)} if with_source else {}
            ),
            storage=self.storage,
            vectorizer=self.vectorizer,
        )

    @property
    def job(self) -> Job:
        return self.store.jobs[JOB_ID]

    @property
    def events(self) -> list[ProgressEvent]:
        return self.bus.events_for(JOB_ID)

    @property
    def shape(self) -> list[tuple[str, str | None, int]]:
        return [(ev.type.value, ev.stage, ev.progress) for ev in self.events]


async def test_success() -> None:
    env = Env(_job())
    await env.runner.run(JOB_ID)
    job = env.job
    assert job.status is JobStatus.SUCCEEDED
    assert (job.stage, job.progress, job.attempts) == ("done", 100, 1)
    assert job.started_at == NOW
    assert job.finished_at == NOW
    key = f"results/{JOB_ID}/vector.svg"
    assert env.storage.objects[key] == ("<svg>é</svg>".encode(), "image/svg+xml")
    assert job.result == {"files": {"svg": key}, "layers": {"garments": 2, "zippers": 1}, "accuracy": None}
    assert env.vectorizer.calls == [(b"JPEGDATA", "jpg", VectorOptions())]


async def test_vectorize_failed() -> None:
    env = Env(_job(), FakeVectorizer(raises=VectorizeFailed("The vectoriser failed on this image.")))
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("vectorize_failed", "The vectoriser failed on this image.")
    assert env.job.finished_at == NOW
    assert f"results/{JOB_ID}/vector.svg" not in env.storage.objects


async def test_vectorize_timeout() -> None:
    env = Env(_job(), FakeVectorizer(raises=VectorizeTimeout("slow")))
    await env.runner.run(JOB_ID)
    assert env.job.error == JobError("vectorize_timeout", "slow")


async def test_unexpected_error_is_internal_error() -> None:
    env = Env(_job(), FakeVectorizer(raises=RuntimeError("secret detail")))
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("internal_error", "Unexpected error while processing the job.")


async def test_terminal_job_is_a_no_op() -> None:
    env = Env(_job(JobStatus.SUCCEEDED))
    await env.runner.run(JOB_ID)
    assert env.vectorizer.calls == []
    assert env.job.status is JobStatus.SUCCEEDED
    assert env.store.committed == 0


async def test_missing_job_is_a_no_op() -> None:
    env = Env()
    await env.runner.run(JOB_ID)
    assert env.vectorizer.calls == []
    assert env.store.committed == 0


async def test_source_resolver_not_found() -> None:
    env = Env(_job(), with_source=False)
    await env.runner.run(JOB_ID)
    assert env.job.error == JobError("source_not_found", "The source image is no longer available.")
    assert env.vectorizer.calls == []


async def test_storage_object_missing() -> None:
    env = Env(_job(), with_object=False)
    await env.runner.run(JOB_ID)
    assert env.job.error == JobError("source_not_found", "The source image is no longer available.")


async def test_redelivery_with_one_attempt_restarts() -> None:
    env = Env(_job(JobStatus.RUNNING, attempts=1))
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.SUCCEEDED
    assert env.job.attempts == 2


async def test_redelivery_with_two_attempts_is_worker_lost() -> None:
    env = Env(_job(JobStatus.RUNNING, attempts=2))
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.FAILED
    assert env.job.error is not None
    assert env.job.error.code == "worker_lost"
    assert env.vectorizer.calls == []


async def test_canceled_during_execute_stays_canceled() -> None:
    env = Env(_job())

    def cancel() -> None:
        stored = env.store.jobs[JOB_ID]
        stored.transition_to(JobStatus.CANCELED, now=NOW)

    env.vectorizer = FakeVectorizer(OUTPUT, on_call=cancel)
    env.runner._vectorizer = env.vectorizer
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.CANCELED
    assert env.job.result is None


async def test_success_publishes_progress_then_completed() -> None:
    env = Env(_job())
    await env.runner.run(JOB_ID)
    assert env.shape == [
        ("progress", "preparing", 0),
        ("progress", "ink", 5),
        ("progress", "curves", 60),
        ("progress", "done", 100),
        ("completed", "done", 100),
    ]
    assert [ev.seq for ev in env.events] == [1, 2, 3, 4, 5]
    assert [ev.message for ev in env.events] == ["Preparing", "Ink", "Curves", "Done", None]


async def test_terminal_event_is_published_after_the_commit() -> None:
    env = Env(_job())
    seen: list[JobStatus] = []

    def hook(_job_id: str, ev: ProgressEvent) -> None:
        if ev.is_terminal:
            seen.append(env.store.jobs[JOB_ID].status)

    env.bus.on_publish = hook
    await env.runner.run(JOB_ID)
    assert seen == [JobStatus.SUCCEEDED]


async def test_vectorize_failure_publishes_failed_with_the_message() -> None:
    env = Env(_job(), FakeVectorizer(raises=VectorizeFailed("The vectoriser failed on this image.")))
    await env.runner.run(JOB_ID)
    last = env.events[-1]
    assert (last.type, last.status, last.message) == (
        EventType.FAILED,
        JobStatus.FAILED,
        "The vectoriser failed on this image.",
    )
    assert (last.stage, last.progress) == ("curves", 60)
    assert [ev.type for ev in env.events].count(EventType.FAILED) == 1


async def test_worker_lost_publishes_a_single_failed_event() -> None:
    env = Env(_job(JobStatus.RUNNING, attempts=2))
    await env.runner.run(JOB_ID)
    assert [(ev.type, ev.message) for ev in env.events] == [
        (EventType.FAILED, "The worker stopped while processing this job.")
    ]


async def test_terminal_or_missing_job_publishes_nothing() -> None:
    terminal = Env(_job(JobStatus.SUCCEEDED))
    await terminal.runner.run(JOB_ID)
    assert terminal.bus.published == []
    missing = Env()
    await missing.runner.run(JOB_ID)
    assert missing.bus.published == []


async def test_canceled_during_execute_publishes_no_terminal_event() -> None:
    env = Env(_job())

    def cancel() -> None:
        env.store.jobs[JOB_ID].transition_to(JobStatus.CANCELED, now=NOW)

    env.runner._vectorizer = FakeVectorizer(OUTPUT, on_call=cancel)
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.CANCELED
    assert not any(ev.is_terminal for ev in env.events)


async def test_publish_failure_does_not_fail_the_job() -> None:
    env = Env(_job())
    env.bus.fail_publish = ConnectionError("redis down")
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.SUCCEEDED
    assert env.bus.published == []


async def test_redelivery_starts_with_preparing_and_retained_progress() -> None:
    job = _job(JobStatus.RUNNING, attempts=1)
    job.report("curves", 60)
    env = Env(job)
    await env.runner.run(JOB_ID)
    first = env.events[0]
    assert (first.type, first.stage, first.progress) == (EventType.PROGRESS, "preparing", 60)
    assert env.events[-1].type is EventType.COMPLETED
