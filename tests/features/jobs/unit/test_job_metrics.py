from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from prometheus_client import REGISTRY

from app.features.jobs.adapters.prometheus_metrics import PrometheusJobMetrics, init_series
from app.features.jobs.domain import Job, JobCanceled, JobType
from app.features.jobs.metrics import JobStoppedMetrics, record_finished
from app.features.jobs.ports import ProgressCallback
from app.features.jobs.runner import JobRunner
from app.features.jobs.service import JobCancelService
from app.features.jobs.state_machine import JobStatus
from app.features.jobs.stopping import JobStopNotifier
from app.features.maintenance.service import StuckJobSweeper
from app.shared.errors import DomainError
from tests.fakes import (
    FakeCancelFlags,
    FakeClock,
    FakeJobQueue,
    FakeProgressBus,
    JobStore,
    RecordingJobMetrics,
    fake_jobs_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)


def _job(status: JobStatus = JobStatus.QUEUED, job_type: JobType = JobType.VECTOR) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=job_type,
        upload_id="u",
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=1),
    )
    job.status = status
    if status is JobStatus.RUNNING:
        job.started_at = NOW - timedelta(hours=1)
    return job


def _sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ---- the Prometheus adapter ----


def test_every_terminal_series_exists_at_zero_after_init() -> None:
    init_series()
    for job_type in ("vector", "sketch"):
        for status in ("succeeded", "failed", "canceled"):
            assert REGISTRY.get_sample_value("jobs_total", {"type": job_type, "status": status}) is not None


def test_job_finished_counts_and_observes_the_duration() -> None:
    job = _job(JobStatus.SUCCEEDED)
    job.started_at = NOW
    job.finished_at = NOW + timedelta(seconds=7)
    before = _sample("jobs_total", type="vector", status="succeeded")
    count_before = _sample("job_duration_seconds_count", type="vector")
    sum_before = _sample("job_duration_seconds_sum", type="vector")
    PrometheusJobMetrics().job_finished(job)
    assert _sample("jobs_total", type="vector", status="succeeded") == before + 1
    assert _sample("job_duration_seconds_count", type="vector") == count_before + 1
    assert _sample("job_duration_seconds_sum", type="vector") == pytest.approx(sum_before + 7)
    assert _sample("job_duration_seconds_bucket", type="vector", le="10.0") >= 1


def test_a_job_that_never_started_is_counted_without_a_duration() -> None:
    job = _job(JobStatus.CANCELED, JobType.SKETCH)
    job.finished_at = NOW
    count_before = _sample("job_duration_seconds_count", type="sketch")
    canceled_before = _sample("jobs_total", type="sketch", status="canceled")
    PrometheusJobMetrics().job_finished(job)
    assert _sample("jobs_total", type="sketch", status="canceled") == canceled_before + 1
    assert _sample("job_duration_seconds_count", type="sketch") == count_before


# ---- record_finished / the hook ----


def test_record_finished_swallows_errors_and_accepts_none() -> None:
    record_finished(None, _job())
    metrics = RecordingJobMetrics(error=RuntimeError("boom"))
    record_finished(metrics, _job(JobStatus.FAILED))
    assert metrics.finished == [("vector", "failed")]


async def test_stopped_hook_counts_the_job() -> None:
    metrics = RecordingJobMetrics()
    await JobStoppedMetrics(metrics).job_stopped(_job(JobStatus.CANCELED), was_running=False)
    assert metrics.finished == [("vector", "canceled")]


# ---- where the runner, cancel and the sweep report ----


class ScriptedRunner(JobRunner):
    def __init__(self, *args: Any, outcome: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        self.outcome = outcome

    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return {"ok": True}


def _runner(store: JobStore, metrics: RecordingJobMetrics, outcome: Any = None) -> ScriptedRunner:
    return ScriptedRunner(
        fake_jobs_uow_factory(store),
        FakeClock(NOW),
        FakeProgressBus(),
        flags=FakeCancelFlags(),
        metrics=metrics,
        cancel_poll_s=0.005,
        publish_interval_s=0,
        save_interval_s=0,
        outcome=outcome,
    )


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (None, "succeeded"),
        (DomainError("nope"), "failed"),
        (RuntimeError("bug"), "failed"),
    ],
)
async def test_runner_reports_the_terminal_status(outcome: Any, expected: str) -> None:
    store = JobStore()
    store.jobs[JOB_ID] = _job()
    metrics = RecordingJobMetrics()
    await _runner(store, metrics, outcome).run(JOB_ID)
    assert metrics.finished == [("vector", expected)]


async def test_runner_reports_nothing_when_the_job_was_already_terminal() -> None:
    store = JobStore()
    store.jobs[JOB_ID] = _job(JobStatus.SUCCEEDED)
    metrics = RecordingJobMetrics()
    await _runner(store, metrics).run(JOB_ID)
    assert metrics.finished == []


async def test_runner_reports_a_job_lost_too_often() -> None:
    store = JobStore()
    job = _job(JobStatus.RUNNING)
    job.attempts = 2
    store.jobs[JOB_ID] = job
    metrics = RecordingJobMetrics()
    await _runner(store, metrics).run(JOB_ID)
    assert metrics.finished == [("vector", "failed")]


async def test_a_runner_without_metrics_still_runs() -> None:
    store = JobStore()
    store.jobs[JOB_ID] = _job()
    runner = ScriptedRunner(
        fake_jobs_uow_factory(store),
        FakeClock(NOW),
        FakeProgressBus(),
        flags=FakeCancelFlags(),
        outcome=None,
    )
    await runner.run(JOB_ID)
    assert store.jobs[JOB_ID].status is JobStatus.SUCCEEDED


async def test_runner_cancel_flag_is_not_double_counted() -> None:
    """A cancel through the API is counted by the notifier hook; the runner adds nothing."""
    store = JobStore()
    store.jobs[JOB_ID] = _job()
    metrics = RecordingJobMetrics()
    runner = _runner(store, metrics, JobCanceled(JOB_ID))
    store.jobs[JOB_ID].transition_to(JobStatus.CANCELED, now=NOW)  # what the API did already
    await runner.run(JOB_ID)
    assert metrics.finished == []


async def test_cancel_service_counts_through_the_notifier_hook() -> None:
    store = JobStore()
    store.jobs[JOB_ID] = _job()
    metrics = RecordingJobMetrics()
    notifier = JobStopNotifier(FakeCancelFlags(), FakeProgressBus(), [JobStoppedMetrics(metrics)])
    service = JobCancelService(
        fake_jobs_uow_factory(store), FakeJobQueue(store), notifier, FakeClock(NOW + timedelta(seconds=1))
    )
    await service.cancel(JOB_ID)
    assert metrics.finished == [("vector", "canceled")]


async def test_sweeper_counts_a_swept_job_as_failed() -> None:
    store = JobStore()
    store.jobs[JOB_ID] = _job(JobStatus.RUNNING)
    metrics = RecordingJobMetrics()
    notifier = JobStopNotifier(FakeCancelFlags(), FakeProgressBus(), [JobStoppedMetrics(metrics)])
    sweeper = StuckJobSweeper(fake_jobs_uow_factory(store), notifier, FakeClock(NOW))
    assert await sweeper.run() == [JOB_ID]
    assert metrics.finished == [("vector", "failed")]
