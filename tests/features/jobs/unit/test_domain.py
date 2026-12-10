from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import EventType, InvalidJobTransition, Job, JobError, JobType, ProgressEvent
from app.features.jobs.state_machine import JobStatus

NOW = datetime(2026, 5, 6, 7, 8, 9, 123456, tzinfo=UTC)
LATER = NOW + timedelta(seconds=30)
JOB_ID = "job_" + "1".zfill(22)


def _job() -> Job:
    return Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={"source": {"type": "upload"}},
        client_ip_hash="h" * 64,
        now=NOW,
        ttl=timedelta(hours=24),
    )


def test_new_defaults_and_expiry() -> None:
    job = _job()
    assert job.status is JobStatus.QUEUED
    assert (job.stage, job.progress, job.attempts) == (None, 0, 0)
    assert job.result is None
    assert job.error is None
    assert job.created_at == NOW.replace(microsecond=0)
    assert job.expires_at == job.created_at + timedelta(hours=24)
    assert job.started_at is None
    assert job.finished_at is None


def test_new_rejects_naive_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        Job.new(
            id=JOB_ID,
            type=JobType.VECTOR,
            upload_id="u",
            params={},
            client_ip_hash="h",
            now=datetime(2026, 1, 1),
            ttl=timedelta(hours=1),
        )


def test_running_sets_started_at_and_counts_attempts() -> None:
    job = _job()
    job.transition_to(JobStatus.RUNNING, now=NOW)
    assert (job.started_at, job.attempts) == (NOW, 1)
    job.transition_to(JobStatus.QUEUED, now=LATER)
    job.transition_to(JobStatus.RUNNING, now=LATER)
    assert (job.started_at, job.attempts) == (LATER, 2)
    assert job.finished_at is None


def test_terminal_sets_finished_at() -> None:
    job = _job()
    job.transition_to(JobStatus.CANCELED, now=LATER)
    assert job.finished_at == LATER


def test_refused_move_is_409_and_leaves_job_unchanged() -> None:
    job = _job()
    with pytest.raises(InvalidJobTransition) as exc_info:
        job.transition_to(JobStatus.SUCCEEDED, now=NOW)
    assert exc_info.value.status == 409
    assert exc_info.value.code == "invalid_state"
    assert exc_info.value.message == f"Job {JOB_ID} cannot go from queued to succeeded"
    assert job.status is JobStatus.QUEUED
    assert (job.attempts, job.started_at, job.finished_at) == (0, None, None)


def test_same_state_refused() -> None:
    with pytest.raises(InvalidJobTransition):
        _job().transition_to(JobStatus.QUEUED, now=NOW)


def test_report_never_lowers_and_clamps() -> None:
    job = _job()
    job.report("a", 40)
    job.report("b", 10)
    assert (job.stage, job.progress) == ("b", 40)
    job.report("c", 250)
    assert job.progress == 100


def test_report_negative_input_does_not_go_below_zero() -> None:
    job = _job()
    job.report("a", -5)
    assert (job.stage, job.progress) == ("a", 0)
    job.report("b", 30)
    job.report("c", -5)
    assert job.progress == 30


def test_from_job_queued_and_running_are_progress_events() -> None:
    job = _job()
    queued = ProgressEvent.from_job(job)
    assert (queued.type, queued.status, queued.seq, queued.message) == (
        EventType.PROGRESS,
        JobStatus.QUEUED,
        0,
        None,
    )
    assert not queued.is_terminal
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.report("ink", 5)
    running = ProgressEvent.from_job(job, message="Ink", seq=4)
    assert (running.type, running.stage, running.progress, running.message, running.seq) == (
        EventType.PROGRESS,
        "ink",
        5,
        "Ink",
        4,
    )
    assert not running.is_terminal


def test_from_job_succeeded_is_completed() -> None:
    job = _job()
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.succeed({"files": {}}, now=LATER)
    ev = ProgressEvent.from_job(job)
    assert (ev.type, ev.status, ev.stage, ev.progress, ev.message) == (
        EventType.COMPLETED,
        JobStatus.SUCCEEDED,
        "done",
        100,
        None,
    )
    assert ev.is_terminal


def test_from_job_failed_uses_error_detail_unless_message_given() -> None:
    job = _job()
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.report("curves", 60)
    job.fail(JobError("vectorize_failed", "nope"), now=LATER)
    ev = ProgressEvent.from_job(job)
    assert (ev.type, ev.status, ev.stage, ev.progress, ev.message) == (
        EventType.FAILED,
        JobStatus.FAILED,
        "curves",
        60,
        "nope",
    )
    assert ev.is_terminal
    assert ProgressEvent.from_job(job, message="custom").message == "custom"


def test_from_job_canceled() -> None:
    job = _job()
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.transition_to(JobStatus.CANCELED, now=LATER)
    ev = ProgressEvent.from_job(job)
    assert (ev.type, ev.status, ev.message) == (EventType.CANCELED, JobStatus.CANCELED, None)
    assert ev.is_terminal


def test_succeed() -> None:
    job = _job()
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.succeed({"files": {"svg": "k"}}, now=LATER)
    assert job.status is JobStatus.SUCCEEDED
    assert job.result == {"files": {"svg": "k"}}
    assert (job.stage, job.progress, job.finished_at) == ("done", 100, LATER)


def test_fail() -> None:
    job = _job()
    job.transition_to(JobStatus.RUNNING, now=NOW)
    job.fail(JobError("vectorize_failed", "x"), now=LATER)
    assert job.status is JobStatus.FAILED
    assert job.error == JobError("vectorize_failed", "x")
    assert job.finished_at == LATER


def test_is_expired() -> None:
    job = _job()
    assert not job.is_expired(job.expires_at - timedelta(seconds=1))
    assert job.is_expired(job.expires_at)


def test_new_keeps_the_sketch_option_id_and_defaults_to_none() -> None:
    assert _job().sketch_option_id is None
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
        sketch_option_id="opt_" + "1".zfill(22),
    )
    assert job.sketch_option_id == "opt_" + "1".zfill(22)
