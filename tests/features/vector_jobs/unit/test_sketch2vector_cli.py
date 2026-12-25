import asyncio
import glob
import json
import os
import tempfile
import time
from pathlib import Path

import pytest
import structlog

from app.features.jobs.domain import JobCanceled
from app.features.vector_jobs.adapters.sketch2vector_cli import (
    Sketch2VectorCli,
    build_args,
    parse_accuracy,
    parse_progress,
    parse_summary,
)
from app.features.vector_jobs.domain import (
    VECTORIZER_OUT_OF_MEMORY,
    ExportFormat,
    VectorizeFailed,
    VectorizerOutOfMemory,
    VectorizerUnavailable,
    VectorizeTimeout,
    VectorOptions,
)
from tests.features.vector_jobs.fake_scripts import write_script

FULL_SUMMARY = [
    "  Outlines: 24  Seams: 126  Fine lines: 58  Stitch rows: 108  Hardware: 6  Zippers: 1  Fills: 0",
    "  Garment outer lines: 2",
]
FULL_LAYERS = {
    "outlines": 24,
    "seams": 126,
    "fine_lines": 58,
    "stitch_rows": 108,
    "hardware": 6,
    "zippers": 1,
    "fills": 0,
    "garments": 2,
}


def test_build_args_defaults_pass_nothing() -> None:
    assert build_args(VectorOptions()) == []


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (VectorOptions(separate_hardware=False), ["--no-details"]),
        (VectorOptions(detect_stitching=False), ["--no-dashes"]),
        (VectorOptions(keep_line_weights=True), ["--keep-widths"]),
        (
            VectorOptions(separate_hardware=False, detect_stitching=False, keep_line_weights=True),
            ["--no-details", "--no-dashes", "--keep-widths"],
        ),
        (VectorOptions(formats=(ExportFormat.PDF,)), []),
    ],
)
def test_build_args(options: VectorOptions, expected: list[str]) -> None:
    assert build_args(options) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("[1/6] Ink        (1376x768, working at x3)", ("ink", 5)),
        ("[2/6] Centre lines", ("centre_lines", 15)),
        ("[3/6] Weights, stitching, details", ("stitching", 35)),
        ("[4/6] Curves", ("curves", 60)),
        ("[5/6] Writing SVG", ("writing", 85)),
        ("[6/6] Done -> /x/out.svg", None),
        ("  Outlines: 24", None),
        ("[7/6] odd", None),
        ("", None),
    ],
)
def test_parse_progress(line: str, expected: tuple[str, int] | None) -> None:
    assert parse_progress(line) == expected


def test_parse_summary_full_and_partial() -> None:
    assert parse_summary(FULL_SUMMARY) == FULL_LAYERS
    assert parse_summary(["  Outlines: 3  Zippers: 0"]) == {"outlines": 3, "zippers": 0}
    assert parse_summary(["nothing here"]) == {}


REPORT_LINE = "  Accuracy (within 1.5px): drawing covered 99.9%, vector on-line 100.0%, F1 99.9%"


def test_parse_accuracy() -> None:
    assert parse_accuracy([*FULL_SUMMARY, REPORT_LINE]) == 0.999
    assert parse_accuracy(["  Accuracy: F1 87.25%"]) == 0.873
    assert parse_accuracy(FULL_SUMMARY) is None
    assert parse_accuracy(["  (report/PDF skipped: pip install cairosvg)"]) is None


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def __call__(self, stage: str, percent: int) -> None:
        self.calls.append((stage, percent))


async def test_ok_script(tmp_path: Path) -> None:
    script = write_script(tmp_path, "ok")
    rec = Recorder()
    cli = Sketch2VectorCli(script)
    out = await cli.vectorize(b"imgbytes", "jpg", VectorOptions(), rec)
    assert rec.calls[0] == ("ink", 5)
    assert rec.calls[-1] == ("writing", 85)
    assert [c[1] for c in rec.calls] == [5, 15, 35, 60, 85]
    assert out.layers == FULL_LAYERS
    assert out.accuracy == 0.999
    assert out.svg.startswith("<svg")


async def test_argv_is_input_first_then_output_then_flags(tmp_path: Path) -> None:
    # The fake script writes argv.json into its cwd (the temp dir), which is deleted afterwards,
    # so run it through a script variant that copies argv next to the test instead.
    script = write_script(tmp_path, "ok")
    marker = tmp_path / "argv_copy.json"
    script.write_text(script.read_text().replace('open("argv.json", "w")', f'open({str(marker)!r}, "w")'))
    await Sketch2VectorCli(script).vectorize(
        b"x", "jpg", VectorOptions(detect_stitching=False, keep_line_weights=True), Recorder()
    )
    argv = json.loads(marker.read_text())
    assert Path(argv[0]).name == "in.jpg"
    assert argv[1] == "-o"
    assert Path(argv[2]).name == "out.svg"
    assert argv[3:] == ["--no-dashes", "--keep-widths", "--report"]


async def test_unreadable_image(tmp_path: Path) -> None:
    with pytest.raises(VectorizeFailed) as exc_info:
        await Sketch2VectorCli(write_script(tmp_path, "fail_read")).vectorize(
            b"x", "jpg", VectorOptions(), Recorder()
        )
    assert exc_info.value.message == "The image could not be read by the vectoriser."


@pytest.mark.parametrize("variant", ["crash", "no_output"])
async def test_failures(tmp_path: Path, variant: str) -> None:
    with pytest.raises(VectorizeFailed) as exc_info:
        await Sketch2VectorCli(write_script(tmp_path, variant)).vectorize(
            b"x", "png", VectorOptions(), Recorder()
        )
    assert exc_info.value.message == "The vectoriser failed on this image."


async def test_missing_summary_is_not_an_error(tmp_path: Path) -> None:
    out = await Sketch2VectorCli(write_script(tmp_path, "no_summary")).vectorize(
        b"x", "jpg", VectorOptions(), Recorder()
    )
    assert out.layers == {}
    assert out.accuracy is None
    assert out.svg.startswith("<svg")


async def test_timeout_kills_the_script(tmp_path: Path) -> None:
    cli = Sketch2VectorCli(write_script(tmp_path, "slow"), timeout_s=0.5)
    start = time.perf_counter()
    with pytest.raises(VectorizeTimeout) as exc_info:
        await cli.vectorize(b"x", "jpg", VectorOptions(), Recorder())
    assert time.perf_counter() - start < 5
    assert exc_info.value.message == "Vectorising took longer than 0.5 s."


async def test_raising_on_progress_propagates(tmp_path: Path) -> None:
    class Stop(Exception):
        pass

    def boom(stage: str, percent: int) -> None:
        raise Stop

    with pytest.raises(Stop):
        await Sketch2VectorCli(write_script(tmp_path, "ok")).vectorize(b"x", "jpg", VectorOptions(), boom)


async def test_job_canceled_from_on_progress_kills_the_script_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs: list[asyncio.subprocess.Process] = []
    real = asyncio.create_subprocess_exec

    async def recording(*args: object, **kwargs: object) -> asyncio.subprocess.Process:
        proc = await real(*args, **kwargs)  # type: ignore[arg-type]
        procs.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recording)
    pattern = os.path.join(tempfile.gettempdir(), "f2v-vector-*")
    before = set(glob.glob(pattern))

    def stop(stage: str, percent: int) -> None:
        raise JobCanceled("job_x")

    cli = Sketch2VectorCli(write_script(tmp_path, "slow_stages"))
    start = time.perf_counter()
    with pytest.raises(JobCanceled):
        await cli.vectorize(b"x", "jpg", VectorOptions(), stop)
    assert time.perf_counter() - start < 5
    assert len(procs) == 1
    assert procs[0].returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(procs[0].pid, 0)
    assert set(glob.glob(pattern)) == before


def _event(logs: list[dict[str, object]], name: str) -> dict[str, object]:
    return next(entry for entry in logs if entry["event"] == name)


async def test_missing_script_is_unavailable_and_nothing_is_spawned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[object] = []

    async def spy(*args: object, **kwargs: object) -> None:
        spawned.append(args)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    with structlog.testing.capture_logs() as logs, pytest.raises(VectorizerUnavailable):
        await Sketch2VectorCli(tmp_path / "missing.py").vectorize(b"x", "jpg", VectorOptions(), Recorder())
    assert _event(logs, "vectorizer_start_failed")["reason"] == "script_missing"
    assert spawned == []


async def test_unspawnable_interpreter_is_unavailable(tmp_path: Path) -> None:
    cli = Sketch2VectorCli(write_script(tmp_path, "ok"), python="/nonexistent/python3")
    with structlog.testing.capture_logs() as logs, pytest.raises(VectorizerUnavailable):
        await cli.vectorize(b"x", "jpg", VectorOptions(), Recorder())
    assert _event(logs, "vectorizer_start_failed")["reason"] == "spawn"


async def test_unwritable_temp_dir_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = write_script(tmp_path, "ok")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
    with structlog.testing.capture_logs() as logs, pytest.raises(VectorizerUnavailable) as exc_info:
        await Sketch2VectorCli(script).vectorize(b"x", "jpg", VectorOptions(), Recorder())
    assert _event(logs, "vectorizer_start_failed")["reason"] == "workspace"
    assert exc_info.value.message == "The vectoriser could not be started on the server."


async def test_crash_mid_run_logs_the_step_and_stderr(tmp_path: Path) -> None:
    rec = Recorder()
    with structlog.testing.capture_logs() as logs, pytest.raises(VectorizeFailed) as exc_info:
        await Sketch2VectorCli(write_script(tmp_path, "crash_mid")).vectorize(
            b"x", "jpg", VectorOptions(), rec
        )
    assert exc_info.value.message == "The vectoriser failed on this image."
    assert "boom" not in exc_info.value.message
    assert [c[0] for c in rec.calls] == ["ink", "centre_lines"]
    entry = _event(logs, "vectorizer_failed")
    assert entry["returncode"] == 1
    assert entry["last_stage"] == "centre_lines"
    assert entry["signal"] is None
    assert "boom at centre lines" in str(entry["stderr_tail"])


async def test_killed_script_is_out_of_memory_and_logs_the_signal(tmp_path: Path) -> None:
    with structlog.testing.capture_logs() as logs, pytest.raises(VectorizerOutOfMemory) as exc_info:
        await Sketch2VectorCli(write_script(tmp_path, "killed")).vectorize(
            b"x", "jpg", VectorOptions(), Recorder()
        )
    entry = _event(logs, "vectorizer_failed")
    assert entry["returncode"] == -9
    assert entry["signal"] == 9
    assert entry["last_stage"] == "ink"
    assert exc_info.value.code == "vectorizer_out_of_memory"
    assert exc_info.value.message == VECTORIZER_OUT_OF_MEMORY


async def test_timeout_is_logged_with_the_last_step(tmp_path: Path) -> None:
    cli = Sketch2VectorCli(write_script(tmp_path, "slow_stages"), timeout_s=0.5)
    with structlog.testing.capture_logs() as logs, pytest.raises(VectorizeTimeout):
        await cli.vectorize(b"x", "jpg", VectorOptions(), Recorder())
    entry = _event(logs, "vectorizer_timeout")
    assert entry["last_stage"] == "ink"
    assert entry["timeout_s"] == 0.5


async def test_success_is_logged(tmp_path: Path) -> None:
    with structlog.testing.capture_logs() as logs:
        await Sketch2VectorCli(write_script(tmp_path, "ok")).vectorize(
            b"x", "jpg", VectorOptions(), Recorder()
        )
    assert _event(logs, "vectorizer_finished")["last_stage"] == "writing"
