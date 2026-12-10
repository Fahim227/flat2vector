import json
import time
from pathlib import Path

import pytest

from app.features.vector_jobs.adapters.sketch2vector_cli import (
    Sketch2VectorCli,
    build_args,
    parse_progress,
    parse_summary,
)
from app.features.vector_jobs.domain import VectorizeFailed, VectorizeTimeout, VectorOptions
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


def test_build_args_every_field_in_order() -> None:
    options = VectorOptions(
        upscale=2.0,
        threshold=120,
        accuracy=0.8,
        corner=25.5,
        min_length=3,
        no_details=True,
        no_fills=True,
        no_dashes=True,
        keep_widths=True,
    )
    assert build_args(options) == [
        "--upscale",
        "2",
        "--threshold",
        "120",
        "--accuracy",
        "0.8",
        "--corner",
        "25.5",
        "--min-length",
        "3",
        "--no-details",
        "--no-fills",
        "--no-dashes",
        "--keep-widths",
    ]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("[1/6] Ink        (1376x768, working at x3)", ("ink", 5)),
        ("[2/6] Centre lines", ("centre_lines", 15)),
        ("[3/6] Weights, stitching, details", ("stitching", 35)),
        ("[4/6] Curves", ("curves", 60)),
        ("[5/6] Writing SVG", ("writing", 85)),
        ("[6/6] Done -> /x/out.svg", ("done", 100)),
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


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def __call__(self, stage: str, percent: int) -> None:
        self.calls.append((stage, percent))


async def test_ok_script(tmp_path: Path) -> None:
    script = write_script(tmp_path, "ok")
    rec = Recorder()
    cli = Sketch2VectorCli(script)
    options = VectorOptions(corner=20, no_fills=True)
    out = await cli.vectorize(b"imgbytes", "jpg", options, rec)
    assert rec.calls[0] == ("ink", 5)
    assert rec.calls[-1] == ("done", 100)
    assert [c[1] for c in rec.calls] == [5, 15, 35, 60, 85, 100]
    assert out.layers == FULL_LAYERS
    assert out.accuracy is None
    assert out.svg.startswith("<svg")


async def test_argv_is_input_first_then_output_then_flags(tmp_path: Path) -> None:
    # The fake script writes argv.json into its cwd (the temp dir), which is deleted afterwards,
    # so run it through a script variant that copies argv next to the test instead.
    script = write_script(tmp_path, "ok")
    marker = tmp_path / "argv_copy.json"
    script.write_text(script.read_text().replace('open("argv.json", "w")', f'open({str(marker)!r}, "w")'))
    await Sketch2VectorCli(script).vectorize(b"x", "jpg", VectorOptions(corner=20, no_fills=True), Recorder())
    argv = json.loads(marker.read_text())
    assert Path(argv[0]).name == "in.jpg"
    assert argv[1] == "-o"
    assert Path(argv[2]).name == "out.svg"
    assert argv[3:] == ["--corner", "20", "--no-fills"]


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
