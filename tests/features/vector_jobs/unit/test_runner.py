from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
import structlog

from app.features.jobs.domain import EventType, Job, JobError, JobType, ProgressEvent
from app.features.jobs.schemas import JobOut
from app.features.jobs.state_machine import JobStatus
from app.features.vector_jobs.domain import (
    ALL_FORMATS,
    RESULT_SAVE_FAILED,
    SOURCE_LOAD_FAILED,
    VECTORIZER_OUT_OF_MEMORY,
    VECTORIZER_UNAVAILABLE,
    ExportFailed,
    ExportFormat,
    SourceImage,
    VectorizeFailed,
    VectorizerOutOfMemory,
    VectorizerUnavailable,
    VectorizeTimeout,
    VectorOptions,
    VectorOutput,
    build_result,
)
from app.features.vector_jobs.runner import VectorJobRunner
from tests.fakes import (
    FakeCancelFlags,
    FakeClock,
    FakeExporter,
    FakeExporterLookup,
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
OUTPUT = VectorOutput(svg="<svg>é</svg>", layers={"garments": 2, "zippers": 1}, accuracy=0.999)
CONTENT_TYPES = {
    ExportFormat.SVG: "image/svg+xml",
    ExportFormat.PDF: "application/pdf",
    ExportFormat.EPS: "application/postscript",
    ExportFormat.PNG: "image/png",
    ExportFormat.ZIP: "application/zip",
}


def _exporters() -> list[FakeExporter]:
    return [FakeExporter(fmt, CONTENT_TYPES[fmt]) for fmt in ALL_FORMATS]


def _job(
    status: JobStatus = JobStatus.QUEUED, attempts: int = 0, params: dict[str, object] | None = None
) -> Job:
    job = Job.new(
        id=JOB_ID,
        type=JobType.VECTOR,
        upload_id=UPLOAD_ID,
        params=params if params is not None else {},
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
        exporters: list[FakeExporter] | None = None,
    ) -> None:
        self.store = JobStore()
        if job is not None:
            self.store.jobs[job.id] = job
        self.storage = InMemoryStorage()
        if with_object:
            self.storage.objects[SOURCE_KEY] = (b"JPEGDATA", "image/jpeg")
        self.vectorizer = vectorizer or FakeVectorizer(OUTPUT)
        self.exporters = exporters if exporters is not None else _exporters()
        self.clock = FakeClock(NOW)
        self.bus = FakeProgressBus()
        self.flags = FakeCancelFlags()
        self.resolver = FakeSourceResolver(
            {UPLOAD_ID: SourceImage(UPLOAD_ID, SOURCE_KEY)} if with_source else {}
        )
        self.runner = VectorJobRunner(
            uow=fake_jobs_uow_factory(self.store),
            clock=self.clock,
            bus=self.bus,
            publish_interval_s=0,
            save_interval_s=0,
            resolver=self.resolver,
            storage=self.storage,
            vectorizer=self.vectorizer,
            exporters=FakeExporterLookup(self.exporters),
            flags=self.flags,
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


async def test_success_stores_every_format() -> None:
    env = Env(_job())
    await env.runner.run(JOB_ID)
    job = env.job
    assert job.status is JobStatus.SUCCEEDED
    assert (job.stage, job.progress, job.attempts) == ("done", 100, 1)
    assert job.started_at == NOW
    assert job.finished_at == NOW
    keys = {fmt: f"results/{JOB_ID}/vector.{fmt.value}" for fmt in ALL_FORMATS}
    for fmt, key in keys.items():
        assert env.storage.objects[key] == (f"{fmt}".encode(), CONTENT_TYPES[fmt])
    assert job.result == build_result(keys, OUTPUT)
    assert job.result == {
        "files": {fmt.value: key for fmt, key in keys.items()},
        "garments": 2,
        "layers": [{"name": "Outer lines", "paths": 2}, {"name": "Zippers", "paths": 1}],
        "accuracy": {"line_f1": 0.999},
    }
    assert env.vectorizer.calls == [(b"JPEGDATA", "jpg", VectorOptions())]


async def test_vectorizer_gets_the_options_from_params() -> None:
    options = VectorOptions(detect_stitching=False, keep_line_weights=True, formats=(ExportFormat.SVG,))
    env = Env(_job(params={"options": options.to_params()}))
    await env.runner.run(JOB_ID)
    assert env.vectorizer.calls == [(b"JPEGDATA", "jpg", options)]


async def test_params_without_options_use_the_defaults() -> None:
    env = Env(_job(params={"source": {"type": "upload"}}))
    await env.runner.run(JOB_ID)
    assert env.vectorizer.calls[0][2] == VectorOptions()
    assert set(env.job.result["files"]) == {f.value for f in ALL_FORMATS}  # type: ignore[index]


async def test_formats_are_exported_in_canonical_order_and_zip_gets_the_others() -> None:
    options = VectorOptions(formats=(ExportFormat.ZIP, ExportFormat.SVG))
    env = Env(_job(params={"options": options.to_params()}))
    await env.runner.run(JOB_ID)
    by_format = {e.format: e for e in env.exporters}
    assert len(by_format[ExportFormat.SVG].calls) == 1
    assert len(by_format[ExportFormat.ZIP].calls) == 1
    assert dict(by_format[ExportFormat.ZIP].calls[0].files) == {ExportFormat.SVG: b"svg"}
    assert list(env.job.result["files"]) == ["svg", "zip"]  # type: ignore[index]
    stored = [k for k in env.storage.objects if k.startswith("results/")]
    assert stored == [f"results/{JOB_ID}/vector.svg", f"results/{JOB_ID}/vector.zip"]


async def test_export_input_carries_the_summary() -> None:
    env = Env(_job())
    await env.runner.run(JOB_ID)
    svg_call = env.exporters[0].calls[0]
    assert (svg_call.job_id, svg_call.svg, svg_call.garments, svg_call.accuracy) == (
        JOB_ID,
        "<svg>é</svg>",
        2,
        0.999,
    )
    assert [(layer.name, layer.paths) for layer in svg_call.layers] == [("Outer lines", 2), ("Zippers", 1)]


async def test_only_requested_formats_are_exported() -> None:
    options = VectorOptions(formats=(ExportFormat.PDF,))
    env = Env(_job(params={"options": options.to_params()}))
    await env.runner.run(JOB_ID)
    assert [(e.format, len(e.calls)) for e in env.exporters] == [
        (fmt, 1 if fmt is ExportFormat.PDF else 0) for fmt in ALL_FORMATS
    ]
    assert list(env.job.result["files"]) == ["pdf"]  # type: ignore[index]


async def test_export_failure_fails_the_job() -> None:
    exporters = _exporters()
    exporters[1] = FakeExporter(
        ExportFormat.PDF, "application/pdf", raises=ExportFailed("Could not create the PDF file.")
    )
    env = Env(_job(), exporters=exporters)
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("export_failed", "Could not create the PDF file.")
    assert env.job.stage == "exporting"
    assert not [k for k in env.storage.objects if k.startswith("results/")]


async def test_missing_exporter_is_unsupported_format() -> None:
    env = Env(_job(), exporters=[e for e in _exporters() if e.format is not ExportFormat.EPS])
    await env.runner.run(JOB_ID)
    assert env.job.error is not None
    assert env.job.error.code == "unsupported_format"


async def test_vectorize_failed() -> None:
    env = Env(_job(), FakeVectorizer(raises=VectorizeFailed("The vectoriser failed on this image.")))
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.FAILED
    assert env.job.error == JobError("vectorize_failed", "The vectoriser failed on this image.")
    assert env.job.finished_at == NOW
    assert not [k for k in env.storage.objects if k.startswith("results/")]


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
        ("progress", "loading_source", 2),
        ("progress", "starting_vectorizer", 4),
        ("progress", "ink", 5),
        ("progress", "curves", 60),
        ("progress", "writing", 85),
        ("progress", "exporting", 90),
        ("progress", "saving_files", 95),
        ("completed", "done", 100),
    ]
    assert [ev.seq for ev in env.events] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert [ev.message for ev in env.events] == [
        "Preparing",
        "Loading the image",
        "Starting the vectoriser",
        "Ink",
        "Curves",
        "Writing SVG",
        "Exporting files",
        "Saving files",
        None,
    ]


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
    assert (last.stage, last.progress) == ("writing", 85)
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


async def test_a_job_with_a_sketch_option_resolves_it_and_uses_the_png_extension() -> None:
    option_id = "opt_" + "1".zfill(22)
    job = _job()
    job.sketch_option_id = option_id
    env = Env(job)
    key = "sketches/job_x/bold.png"
    env.resolver.sources[option_id] = SourceImage(UPLOAD_ID, key, option_id)
    env.storage.objects[key] = (b"PNGDATA", "image/png")
    await env.runner.run(JOB_ID)
    assert env.job.status is JobStatus.SUCCEEDED
    assert env.vectorizer.calls == [(b"PNGDATA", "png", VectorOptions())]


async def test_a_missing_sketch_option_is_source_not_found() -> None:
    job = _job()
    job.sketch_option_id = "opt_" + "9".zfill(22)
    env = Env(job)
    await env.runner.run(JOB_ID)
    assert env.job.error == JobError("source_not_found", "The source image is no longer available.")


async def test_canceled_before_vectorise_never_calls_the_vectorizer() -> None:
    env = Env(_job())
    env.flags.flags.add(JOB_ID)
    env.job.transition_to(JobStatus.CANCELED, now=NOW)
    await env.runner.run(JOB_ID)  # status already terminal: _start skips
    assert env.vectorizer.calls == []

    env = Env(_job())
    # the flag appears after _start but before the vectoriser: checkpoint raises
    original_get = env.storage.get

    async def get_then_flag(key: str) -> bytes:
        env.flags.flags.add(JOB_ID)
        env.job.transition_to(JobStatus.CANCELED, now=NOW)
        return await original_get(key)

    env.storage.get = get_then_flag  # type: ignore[method-assign]
    await env.runner.run(JOB_ID)
    assert env.vectorizer.calls == []
    assert not [k for k in env.storage.objects if k.startswith(f"results/{JOB_ID}/")]
    assert env.job.status is JobStatus.CANCELED


async def test_canceled_after_the_first_export_stores_nothing() -> None:
    env = Env(_job())
    first = env.exporters[0]
    original_export = first.export

    def export_then_cancel(data: object) -> bytes:
        out = original_export(data)  # type: ignore[arg-type]
        env.flags.flags.add(JOB_ID)
        env.job.transition_to(JobStatus.CANCELED, now=NOW)
        return out

    first.export = export_then_cancel  # type: ignore[method-assign]
    seen_during: list[set[str]] = []
    original_put = env.storage.put

    async def put(key: str, data: bytes, content_type: str) -> None:
        await original_put(key, data, content_type)
        seen_during.append({k for k in env.storage.objects if k.startswith(f"results/{JOB_ID}/")})

    env.storage.put = put  # type: ignore[method-assign]
    await env.runner.run(JOB_ID)
    assert seen_during == []
    assert [k for k in env.storage.objects if k.startswith(f"results/{JOB_ID}/")] == []
    assert len(env.exporters[1].calls) == 0
    assert env.job.status is JobStatus.CANCELED


def _env_missing_source() -> Env:
    return Env(_job(), with_source=False)


def _env_missing_object() -> Env:
    return Env(_job(), with_object=False)


def _env_get_fails() -> Env:
    env = Env(_job())
    env.storage.fail_get = RuntimeError("secret")
    return env


def _env_unavailable() -> Env:
    return Env(_job(), FakeVectorizer(stages=(), raises=VectorizerUnavailable(VECTORIZER_UNAVAILABLE)))


def _env_killed_at_stitching() -> Env:
    stages = (("ink", 5), ("centre_lines", 15), ("stitching", 35))
    return Env(_job(), FakeVectorizer(stages=stages, raises=VectorizerOutOfMemory(VECTORIZER_OUT_OF_MEMORY)))


def _env_crash_at_centre_lines() -> Env:
    stages = (("ink", 5), ("centre_lines", 15))
    return Env(
        _job(), FakeVectorizer(stages=stages, raises=VectorizeFailed("The vectoriser failed on this image."))
    )


def _env_timeout_at_stitching() -> Env:
    stages = (("ink", 5), ("centre_lines", 15), ("stitching", 35))
    return Env(_job(), FakeVectorizer(stages=stages, raises=VectorizeTimeout("slow")))


def _env_export_fails() -> Env:
    exporters = _exporters()
    exporters[1] = FakeExporter(
        ExportFormat.PDF, "application/pdf", raises=ExportFailed("Could not create the PDF file.")
    )
    return Env(_job(), exporters=exporters)


def _env_exporter_missing() -> Env:
    return Env(_job(), exporters=[e for e in _exporters() if e.format is not ExportFormat.EPS])


def _env_put_fails() -> Env:
    env = Env(_job())
    env.storage.fail_put = RuntimeError("secret")
    return env


def _env_vectorizer_crashes() -> Env:
    return Env(_job(), FakeVectorizer(raises=RuntimeError("secret")))


@pytest.mark.parametrize(
    ("make_env", "stage", "progress", "code", "detail"),
    [
        (_env_missing_source, "loading_source", 2, "source_not_found", None),
        (_env_missing_object, "loading_source", 2, "source_not_found", None),
        (_env_get_fails, "loading_source", 2, "storage_unavailable", SOURCE_LOAD_FAILED),
        (_env_unavailable, "starting_vectorizer", 4, "vectorizer_unavailable", VECTORIZER_UNAVAILABLE),
        (_env_crash_at_centre_lines, "centre_lines", 15, "vectorize_failed", None),
        (_env_killed_at_stitching, "stitching", 35, "vectorizer_out_of_memory", VECTORIZER_OUT_OF_MEMORY),
        (_env_timeout_at_stitching, "stitching", 35, "vectorize_timeout", None),
        (_env_export_fails, "exporting", 90, "export_failed", None),
        (_env_exporter_missing, "exporting", 90, "unsupported_format", None),
        (_env_put_fails, "saving_files", 95, "storage_unavailable", RESULT_SAVE_FAILED),
        (_env_vectorizer_crashes, "writing", 85, "internal_error", None),
    ],
)
async def test_failure_reports_the_step(
    make_env: Callable[[], Env], stage: str, progress: int, code: str, detail: str | None
) -> None:
    env = make_env()
    await env.runner.run(JOB_ID)
    job = env.job
    assert job.status is JobStatus.FAILED
    assert (job.stage, job.progress) == (stage, progress)
    assert job.error is not None
    assert job.error.code == code
    if detail is not None:
        assert job.error.detail == detail
    assert "secret" not in job.error.detail
    last = env.events[-1]
    assert (last.type, last.stage) == (EventType.FAILED, stage)
    out = JobOut.from_domain(job).error
    assert out is not None
    assert out.stage == stage


async def test_storage_failures_are_logged_with_the_key() -> None:
    env = _env_get_fails()
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    event = next(e for e in logs if e["event"] == "source_download_failed")
    assert event["storage_key"] == SOURCE_KEY

    env = _env_put_fails()
    with structlog.testing.capture_logs() as logs:
        await env.runner.run(JOB_ID)
    event = next(e for e in logs if e["event"] == "result_upload_failed")
    assert event["format"] == "svg"
    assert event["storage_key"] == f"results/{JOB_ID}/vector.svg"
