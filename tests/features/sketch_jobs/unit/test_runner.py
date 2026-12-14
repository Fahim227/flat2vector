from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any

import pytest
import structlog
from PIL import Image

from app.features.jobs.domain import EventType, Job, JobError, JobType, ProgressEvent
from app.features.jobs.state_machine import JobStatus
from app.features.sketch_jobs.adapters.fake import render_fake_sketch
from app.features.sketch_jobs.domain import (
    JOB_NOT_RUNNING,
    AiRefused,
    AiRequestRejected,
    AiTimeout,
    AiUnavailable,
    PhotoSource,
    SketchParams,
    SketchStyle,
    build_sketch_result,
)
from app.features.sketch_jobs.prompt import PromptBuilder
from app.features.sketch_jobs.runner import SketchJobRunner
from tests.fakes import (
    FakeAiBudget,
    FakeClock,
    FakeIds,
    FakePhotoResolver,
    FakeProgressBus,
    InMemoryStorage,
    JobStore,
    ScriptedSketchGenerator,
    fake_sketch_uow_factory,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
JOB_ID = "job_" + "1".zfill(22)
UPLOAD_ID = "upl_" + "1".zfill(22)
PHOTO_KEY = f"uploads/{UPLOAD_ID}/original.jpg"
T, C, B = SketchStyle.TECHNICAL, SketchStyle.CLEAN, SketchStyle.BOLD
STAGE_MESSAGE = "Drawing flat sketches"


def _jpeg() -> bytes:
    out = BytesIO()
    Image.new("RGB", (300, 200), (120, 30, 30)).save(out, format="JPEG")
    return out.getvalue()


def _job(
    status: JobStatus = JobStatus.QUEUED, params: dict[str, Any] | None = None, progress: int = 0
) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.SKETCH,
        upload_id=UPLOAD_ID,
        params=params if params is not None else SketchParams().to_params(),
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    job.status = status
    job.progress = progress
    return job


class Env:
    def __init__(
        self,
        job: Job | None = None,
        script: dict[SketchStyle, list[bytes | Exception]] | None = None,
        *,
        with_photo: bool = True,
        with_object: bool = True,
    ) -> None:
        self.budget = FakeAiBudget()
        self.store = JobStore()
        if job is not None:
            self.store.jobs[job.id] = job
        self.storage = InMemoryStorage()
        if with_object:
            self.storage.objects[PHOTO_KEY] = (_jpeg(), "image/jpeg")
        self.generator = ScriptedSketchGenerator(script)
        self.bus = FakeProgressBus()
        self.prompts = PromptBuilder()
        self.runner = SketchJobRunner(
            uow=fake_sketch_uow_factory(self.store),
            clock=FakeClock(NOW),
            bus=self.bus,
            photos=FakePhotoResolver({UPLOAD_ID: PhotoSource(UPLOAD_ID, PHOTO_KEY)} if with_photo else {}),
            storage=self.storage,
            generator=self.generator,
            prompts=self.prompts,
            ids=FakeIds(),
            cost_per_image_usd=0.039,
            budget=self.budget,
        )

    @property
    def job(self) -> Job:
        return self.store.jobs[JOB_ID]

    @property
    def events(self) -> list[ProgressEvent]:
        return self.bus.events_for(JOB_ID)

    def shape(self) -> list[tuple[str, str | None, int]]:
        return [(e.type.value, e.stage, e.progress) for e in self.events]


# ---- start ----


async def test_start_runs_the_job_and_returns_the_styles_in_request_order() -> None:
    params = SketchParams(styles=(B, T)).to_params()
    env = Env(_job(params=params))
    assert await env.runner.start(JOB_ID) == [B, T]
    assert env.job.status is JobStatus.RUNNING
    assert env.job.attempts == 1
    assert (env.job.stage, env.job.progress) == ("generating", 10)
    (event,) = env.events
    assert (event.type, event.stage, event.progress, event.message) == (
        EventType.PROGRESS,
        "generating",
        10,
        STAGE_MESSAGE,
    )


@pytest.mark.parametrize("status", [JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.RUNNING])
async def test_start_skips_terminal_and_already_running_jobs(status: JobStatus) -> None:
    env = Env(_job(status))
    assert await env.runner.start(JOB_ID) is None
    assert env.events == []
    assert env.job.status is status


async def test_start_missing_job() -> None:
    env = Env()
    assert await env.runner.start(JOB_ID) is None
    assert env.events == []


async def test_start_with_corrupt_params_fails_the_job() -> None:
    env = Env(_job(params={"styles": ["sepia"]}))
    assert await env.runner.start(JOB_ID) is None
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("internal_error", "Unexpected error while processing the job.")
    assert [e.type for e in env.events] == [EventType.FAILED]


# ---- generate ----


async def _running(script: dict[SketchStyle, list[bytes | Exception]] | None = None, **kw: Any) -> Env:
    env = Env(_job(JobStatus.RUNNING, progress=10), script, **kw)
    return env


async def test_generate_success() -> None:
    env = await _running()
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert out.ok and out.calls == 1 and out.retry is False and out.error is None
    key = f"sketches/{JOB_ID}/technical.png"
    data, content_type = env.storage.objects[key]
    assert content_type == "image/png"
    assert Image.open(BytesIO(data)).size == (1024, 1024)
    option = env.store.options[out.option_id or ""]
    assert (option.job_id, option.style, option.storage_key) == (JOB_ID, T, key)
    assert env.job.progress == 36
    assert env.shape() == [("progress", "generating", 36)]
    assert env.events[0].message == STAGE_MESSAGE
    (mime, style, prompt) = env.generator.calls[0]
    assert (mime, style) == ("image/jpeg", T)
    assert prompt == env.prompts.build(T, SketchParams().garment)
    assert env.generator.images[0][:2] == b"\xff\xd8"


@pytest.mark.parametrize("error", [AiUnavailable("x"), AiTimeout("x")])
async def test_generate_retryable_error_asks_for_a_retry(error: Exception) -> None:
    env = await _running({T: [error]})
    out = await env.runner.generate(JOB_ID, T, attempt=2, final=False)
    assert (out.ok, out.retry, out.error, out.calls) == (False, True, error.code, 2)  # type: ignore[attr-defined]
    assert env.store.options == {}
    assert env.job.progress == 10
    assert env.events == []


@pytest.mark.parametrize(
    ("error", "code"), [(AiUnavailable("x"), "ai_unavailable"), (AiTimeout("x"), "ai_timeout")]
)
async def test_generate_retryable_error_on_the_last_attempt_is_final(error: Exception, code: str) -> None:
    env = await _running({T: [error]})
    out = await env.runner.generate(JOB_ID, T, attempt=4, final=True)
    assert (out.ok, out.retry, out.error, out.calls) == (False, False, code, 4)
    assert env.job.progress == 36
    assert env.shape() == [("progress", "generating", 36)]


@pytest.mark.parametrize(
    ("error", "code"), [(AiRefused("no"), "ai_refused"), (AiRequestRejected("bad"), "ai_request_rejected")]
)
async def test_generate_non_retryable_error_is_final_at_once(error: Exception, code: str) -> None:
    env = await _running({T: [error]})
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert (out.ok, out.retry, out.error, out.calls) == (False, False, code, 1)
    assert env.job.progress == 36


async def test_generate_junk_image_is_refused() -> None:
    env = await _running({T: [b"junk"]})
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert (out.ok, out.error, out.calls) == (False, "ai_refused", 1)
    assert env.store.options == {}
    assert env.job.progress == 36


@pytest.mark.parametrize("kw", [{"with_object": False}, {"with_photo": False}])
async def test_generate_missing_source(kw: dict[str, bool]) -> None:
    env = await _running(**kw)
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert (out.ok, out.error, out.calls) == (False, "source_not_found", 0)
    assert env.generator.calls == []
    assert env.job.progress == 36


async def test_generate_undecodable_photo_is_source_not_found() -> None:
    env = await _running()
    env.storage.objects[PHOTO_KEY] = (b"not an image", "image/jpeg")
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert out.error == "source_not_found"
    assert env.generator.calls == []


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.FAILED, JobStatus.SUCCEEDED])
async def test_generate_for_a_job_that_is_not_running(status: JobStatus) -> None:
    env = Env(_job(status))
    out = await env.runner.generate(JOB_ID, T, attempt=2, final=False)
    assert (out.ok, out.error, out.calls) == (False, JOB_NOT_RUNNING, 1)
    assert env.generator.calls == []
    assert env.events == []


async def test_generate_for_a_missing_job() -> None:
    out = await Env().runner.generate(JOB_ID, T, attempt=1, final=False)
    assert out.error == JOB_NOT_RUNNING


async def test_generate_redelivery_returns_the_existing_option() -> None:
    env = await _running()
    first = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    events = len(env.events)
    again = await env.runner.generate(JOB_ID, T, attempt=2, final=False)
    assert (again.ok, again.option_id, again.calls) == (True, first.option_id, 1)
    assert len(env.generator.calls) == 1
    assert len(env.events) == events
    assert env.job.progress == 36


async def test_generate_job_cancelled_while_the_ai_works() -> None:
    env = await _running()

    async def cancel_during_call(*_: Any, **__: Any) -> bytes:
        env.store.jobs[JOB_ID].status = JobStatus.FAILED
        return render_fake_sketch(T)

    env.generator.generate = cancel_during_call  # type: ignore[method-assign]
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert (out.ok, out.error, out.calls) == (False, JOB_NOT_RUNNING, 1)
    assert env.store.options == {}
    assert f"sketches/{JOB_ID}/technical.png" not in env.storage.objects  # the late PNG is deleted


async def test_generate_late_png_delete_failure_is_logged_and_outcome_unchanged() -> None:
    env = await _running()

    async def cancel_during_call(*_: Any, **__: Any) -> bytes:
        env.store.jobs[JOB_ID].status = JobStatus.CANCELED
        return render_fake_sketch(T)

    env.generator.generate = cancel_during_call  # type: ignore[method-assign]
    env.storage.fail_delete = RuntimeError("store down")
    with structlog.testing.capture_logs() as logs:
        out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert (out.ok, out.error, out.calls) == (False, JOB_NOT_RUNNING, 1)
    assert any(entry["event"] == "sketch_orphan_delete_failed" for entry in logs)


async def test_generate_unexpected_error_is_internal_error() -> None:
    env = await _running({T: [RuntimeError("boom")]})
    out = await env.runner.generate(JOB_ID, T, attempt=1, final=False)
    assert (out.ok, out.error, out.retry, out.calls) == (False, "internal_error", False, 1)
    assert env.job.progress == 36


async def test_generate_unexpected_error_before_the_call_counts_no_call() -> None:
    env = await _running()
    env.runner._prompts = None  # type: ignore[assignment]  # build() raises AttributeError
    out = await env.runner.generate(JOB_ID, T, attempt=3, final=False)
    assert (out.error, out.calls) == ("internal_error", 2)


# ---- finalize ----


async def _all_ok(env: Env, styles: tuple[SketchStyle, ...] = (T, C, B)) -> list[dict[str, Any]]:
    return [(await env.runner.generate(JOB_ID, s, attempt=1, final=False)).to_dict() for s in styles]


async def test_finalize_success() -> None:
    env = await _running()
    results = await _all_ok(env)
    await env.runner.finalize(JOB_ID, results)
    job = env.job
    assert job.status is JobStatus.SUCCEEDED
    assert (job.stage, job.progress) == ("done", 100)
    options = [env.store.options[r["option_id"]] for r in results]
    assert job.result == build_sketch_result(options, [], 3, 0.039)
    assert job.result["usage"] == {"calls": 3, "images": 3, "estimated_cost_usd": 0.117}  # type: ignore[index]
    assert env.events[-1].type is EventType.COMPLETED


async def test_finalize_partial_success_lists_failed_styles() -> None:
    env = await _running({B: [AiRefused("no")]})
    results = await _all_ok(env)
    await env.runner.finalize(JOB_ID, results)
    assert env.job.status is JobStatus.SUCCEEDED
    assert env.job.result["failed_styles"] == ["bold"]  # type: ignore[index]
    assert [o["style"] for o in env.job.result["options"]] == ["technical", "clean"]  # type: ignore[index]


async def test_finalize_all_refused_fails_with_that_code() -> None:
    env = await _running({s: [AiRefused("no")] for s in (T, C, B)})
    results = await _all_ok(env)
    await env.runner.finalize(JOB_ID, results)
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("ai_refused", "The AI could not draw a flat sketch from this photo.")
    last = env.events[-1]
    assert (last.type, last.stage) == (EventType.FAILED, "generating")


async def test_finalize_mixed_codes_is_sketch_failed() -> None:
    env = await _running({T: [AiRefused("no")], C: [AiRequestRejected("x")], B: [AiRefused("no")]})
    await env.runner.finalize(JOB_ID, await _all_ok(env))
    assert env.job.error == JobError("sketch_failed", "None of the sketches could be made.")


async def test_finalize_ignores_malformed_results() -> None:
    env = Env(_job(JobStatus.RUNNING, params=SketchParams(styles=(T,)).to_params()))
    await env.runner.finalize(JOB_ID, ["junk", {"style": "technical"}])
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("internal_error", "Unexpected error while processing the job.")


async def test_finalize_skips_a_terminal_job() -> None:
    env = Env(_job(JobStatus.FAILED))
    await env.runner.finalize(JOB_ID, [])
    assert env.job.status is JobStatus.FAILED
    assert env.events == []


async def test_finalize_missing_job() -> None:
    env = Env()
    await env.runner.finalize(JOB_ID, [])
    assert env.events == []


async def test_finalize_with_corrupt_params_fails_the_job() -> None:
    env = Env(_job(JobStatus.RUNNING, params={"styles": ["sepia"]}))
    await env.runner.finalize(JOB_ID, [])
    assert env.job.error is not None
    assert env.job.error.code == "internal_error"
    assert env.events[-1].type is EventType.FAILED


async def test_finalize_counts_retries_in_calls() -> None:
    env = await _running({C: [AiUnavailable("x")]})
    results = [(await env.runner.generate(JOB_ID, T, attempt=1, final=False)).to_dict()]
    retry = await env.runner.generate(JOB_ID, C, attempt=1, final=False)
    assert retry.retry
    results.append((await env.runner.generate(JOB_ID, C, attempt=2, final=False)).to_dict())
    results.append((await env.runner.generate(JOB_ID, B, attempt=1, final=False)).to_dict())
    await env.runner.finalize(JOB_ID, results)
    assert env.job.result["usage"]["calls"] == 4  # type: ignore[index]


async def test_publish_failures_are_swallowed() -> None:
    env = Env(_job())
    env.bus.fail_publish = RuntimeError("redis down")
    assert await env.runner.start(JOB_ID) == [T, C, B]
    assert env.job.status is JobStatus.RUNNING


# ---- the whole sequence ----


async def test_full_sequence_events() -> None:
    env = Env(_job())
    styles = await env.runner.start(JOB_ID)
    assert styles == [T, C, B]
    results = [(await env.runner.generate(JOB_ID, s, attempt=1, final=False)).to_dict() for s in styles]
    await env.runner.finalize(JOB_ID, results)
    assert env.shape() == [
        ("progress", "generating", 10),
        ("progress", "generating", 36),
        ("progress", "generating", 62),
        ("progress", "generating", 88),
        ("completed", "done", 100),
    ]
    assert [e.seq for e in env.events] == [1, 2, 3, 4, 5]


# ---- AI budget settlement ----

RESERVATION = {"day": "2026-12-11", "images": 3, "unit_cost_micros": 39000}


def _budgeted(status: JobStatus = JobStatus.RUNNING, *, params: dict[str, Any] | None = None) -> Job:
    base = params if params is not None else SketchParams().to_params()
    return _job(status, params={**base, "budget": RESERVATION}, progress=10)


async def test_finalize_settles_the_stored_images_and_all_calls() -> None:
    env = Env(_budgeted(), {B: [AiRefused("no")]})
    results = await _all_ok(env)
    await env.runner.finalize(JOB_ID, results)
    assert env.job.status is JobStatus.SUCCEEDED
    ((reservation, images, calls),) = env.budget.settled
    assert (reservation.job_id, reservation.images, reservation.unit_cost_micros) == (JOB_ID, 3, 39000)
    assert (images, calls) == (2, 3)
    assert env.budget.settled[0][0].day.isoformat() == "2026-12-11"


async def test_finalize_settles_after_the_commit_and_before_the_event() -> None:
    env = Env(_budgeted())
    results = await _all_ok(env)
    seen: list[tuple[JobStatus, int]] = []

    async def spy(*_: Any, **__: Any) -> None:
        seen.append((env.job.status, len(env.events)))

    env.budget.settle = spy  # type: ignore[method-assign]
    before = len(env.events)
    await env.runner.finalize(JOB_ID, results)
    assert seen == [(JobStatus.SUCCEEDED, before)]
    assert len(env.events) == before + 1


async def test_finalize_all_failed_settles_zero_images() -> None:
    env = Env(_budgeted(), {s: [AiRefused("no")] for s in (T, C, B)})
    await env.runner.finalize(JOB_ID, await _all_ok(env))
    assert env.job.status is JobStatus.FAILED
    ((_, images, calls),) = env.budget.settled
    assert (images, calls) == (0, 3)


async def test_start_with_corrupt_params_settles_zero_zero() -> None:
    env = Env(_budgeted(JobStatus.QUEUED, params={"styles": ["sepia"]}))
    assert await env.runner.start(JOB_ID) is None
    ((_, images, calls),) = env.budget.settled
    assert (images, calls) == (0, 0)


async def test_finalize_corrupt_params_settles_zero_images() -> None:
    env = Env(_budgeted(params={"styles": ["sepia"]}))
    await env.runner.finalize(JOB_ID, [])
    ((_, images, _calls),) = env.budget.settled
    assert images == 0


async def test_job_without_a_reservation_is_not_settled() -> None:
    env = await _running()
    await env.runner.finalize(JOB_ID, await _all_ok(env))
    assert env.budget.settled == []


async def test_settle_failure_does_not_fail_the_job() -> None:
    env = Env(_budgeted())
    results = await _all_ok(env)
    env.budget.fail_settle = RuntimeError("redis down")
    with structlog.testing.capture_logs() as logs:
        await env.runner.finalize(JOB_ID, results)
    assert env.job.status is JobStatus.SUCCEEDED
    assert env.events[-1].type is EventType.COMPLETED
    assert "ai_budget_settle_failed" in [e["event"] for e in logs]


async def test_terminal_job_is_not_settled() -> None:
    env = Env(_budgeted(JobStatus.SUCCEEDED))
    await env.runner.finalize(JOB_ID, [])
    assert env.budget.settled == []
