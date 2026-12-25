import base64
from datetime import UTC, datetime, timedelta

import pytest

from app.features.jobs.domain import (
    IDEMPOTENCY_DIFFERENT_REQUEST,
    IDEMPOTENCY_EXPIRED,
    RUN_HARD_LIMIT_S,
    EventType,
    IdempotencyConflict,
    InvalidCursor,
    InvalidJobTransition,
    Job,
    JobCanceled,
    JobCursor,
    JobError,
    JobType,
    ProgressEvent,
    request_fingerprint,
)
from app.features.jobs.state_machine import JobStatus
from app.shared.errors import DomainError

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


def _keyed(key: str | None, request_hash: str | None) -> Job:
    return Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="upl_" + "1".zfill(22),
        params={},
        client_ip_hash="h" * 64,
        now=NOW,
        ttl=timedelta(hours=24),
        idempotency_key=key,
        request_hash=request_hash,
    )


def test_request_fingerprint_ignores_key_order_and_differs_on_values() -> None:
    a = request_fingerprint({"type": "vector", "options": {"a": 1, "b": [1, 2]}})
    assert a == request_fingerprint({"options": {"b": [1, 2], "a": 1}, "type": "vector"})
    assert a != request_fingerprint({"type": "vector", "options": {"a": 2, "b": [1, 2]}})
    assert a != request_fingerprint({"type": "vector", "options": {"a": 1, "b": [2, 1]}})
    assert len(a) == 64


def test_new_stores_key_and_hash() -> None:
    job = _keyed("k", "abc")
    assert (job.idempotency_key, job.request_hash) == ("k", "abc")
    plain = _job()
    assert (plain.idempotency_key, plain.request_hash) == (None, None)


@pytest.mark.parametrize(("key", "request_hash"), [("k", None), (None, "abc")])
def test_new_needs_key_and_hash_together(key: str | None, request_hash: str | None) -> None:
    with pytest.raises(ValueError, match="together"):
        _keyed(key, request_hash)


def test_ensure_replay_of_same_hash_is_fine() -> None:
    _keyed("k", "abc").ensure_replay_of("abc", now=NOW)


def test_ensure_replay_of_other_hash_conflicts() -> None:
    with pytest.raises(IdempotencyConflict) as exc:
        _keyed("k", "abc").ensure_replay_of("zzz", now=NOW)
    assert exc.value.message == IDEMPOTENCY_DIFFERENT_REQUEST
    assert (exc.value.code, exc.value.status) == ("idempotency_conflict", 409)
    assert exc.value.problem_title() == "Idempotency key reused"


def test_ensure_replay_of_expired_job_conflicts() -> None:
    job = _keyed("k", "abc")
    with pytest.raises(IdempotencyConflict) as exc:
        job.ensure_replay_of("abc", now=job.expires_at)
    assert exc.value.message == IDEMPOTENCY_EXPIRED


def test_run_hard_limits() -> None:
    assert RUN_HARD_LIMIT_S[JobType.VECTOR] == 330
    assert RUN_HARD_LIMIT_S[JobType.SKETCH] == 600


def test_job_canceled_is_not_a_domain_error() -> None:
    exc = JobCanceled(JOB_ID)
    assert not isinstance(exc, DomainError)
    assert exc.job_id == JOB_ID


def test_new_stores_client_id_hash_and_defaults_to_none() -> None:
    assert _job().client_id_hash is None
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id="u",
        params={},
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=1),
        client_id_hash="c" * 64,
    )
    assert job.client_id_hash == "c" * 64


def test_cursor_round_trip() -> None:
    cursor = JobCursor(NOW.replace(microsecond=0), JOB_ID)
    encoded = cursor.encode()
    assert "=" not in encoded
    assert JobCursor.decode(encoded) == cursor


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "!!!",
        _b64("abc"),
        _b64(f"-5:{JOB_ID}"),
        _b64("1:not_a_job"),
        _b64(f"99999999999999999999:{JOB_ID}"),
        _b64(f"1.5:{JOB_ID}"),
        base64.urlsafe_b64encode(b"\xff\xfe:x").decode(),
    ],
)
def test_cursor_decode_rejects_garbage(raw: str) -> None:
    with pytest.raises(InvalidCursor) as exc:
        JobCursor.decode(raw)
    assert exc.value.status == 400
    assert exc.value.code == "invalid_cursor"
