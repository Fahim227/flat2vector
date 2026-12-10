import asyncio
import re
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

import structlog

from app.features.jobs.ports import ProgressCallback
from app.features.vector_jobs.domain import (
    VECTORIZE_TIMEOUT_S,
    VectorizeFailed,
    VectorizeTimeout,
    VectorOptions,
    VectorOutput,
)

log = structlog.get_logger(__name__)

STAGES: dict[int, tuple[str, int]] = {
    1: ("ink", 5),
    2: ("centre_lines", 15),
    3: ("stitching", 35),
    4: ("curves", 60),
    5: ("writing", 85),
}

_PROGRESS_RE = re.compile(r"^\[(\d)/6\]")
_SUMMARY_PATTERNS: dict[str, re.Pattern[str]] = {
    "outlines": re.compile(r"Outlines:\s*(\d+)"),
    "seams": re.compile(r"Seams:\s*(\d+)"),
    "fine_lines": re.compile(r"Fine lines:\s*(\d+)"),
    "stitch_rows": re.compile(r"Stitch rows:\s*(\d+)"),
    "hardware": re.compile(r"Hardware:\s*(\d+)"),
    "zippers": re.compile(r"Zippers:\s*(\d+)"),
    "fills": re.compile(r"Fills:\s*(\d+)"),
    "garments": re.compile(r"Garment outer lines:\s*(\d+)"),
}
_ACCURACY_RE = re.compile(r"F1 (\d+(?:\.\d+)?)%")
_STDERR_TAIL_BYTES = 4096


def build_args(options: VectorOptions) -> list[str]:
    args: list[str] = []
    if not options.separate_hardware:
        args.append("--no-details")
    if not options.detect_stitching:
        args.append("--no-dashes")
    if options.keep_line_weights:
        args.append("--keep-widths")
    return args


def parse_progress(line: str) -> tuple[str, int] | None:
    match = _PROGRESS_RE.match(line)
    if match is None:
        return None
    return STAGES.get(int(match.group(1)))


def parse_summary(lines: Iterable[str]) -> dict[str, int]:
    text = "\n".join(lines)
    layers: dict[str, int] = {}
    for key, pattern in _SUMMARY_PATTERNS.items():
        match = pattern.search(text)
        if match is not None:
            layers[key] = int(match.group(1))
    return layers


def parse_accuracy(lines: Iterable[str]) -> float | None:
    """The last ``F1 <n>%`` in the script's ``--report`` output, as a 0-1 fraction."""
    value: float | None = None
    for line in lines:
        match = _ACCURACY_RE.search(line)
        if match is not None:
            value = round(float(match.group(1)) / 100, 3)
    return value


class Sketch2VectorCli:
    """Runs the user's vectoriser script as a subprocess, exactly as it is."""

    def __init__(
        self, script: Path, *, timeout_s: float = VECTORIZE_TIMEOUT_S, python: str = sys.executable
    ) -> None:
        self._script = script
        self._timeout_s = timeout_s
        self._python = python

    async def vectorize(
        self, image: bytes, extension: str, options: VectorOptions, on_progress: ProgressCallback
    ) -> VectorOutput:
        with tempfile.TemporaryDirectory(prefix="f2v-vector-") as tmp:
            tmpdir = Path(tmp)
            in_path = tmpdir / f"in.{extension}"
            out_path = tmpdir / "out.svg"
            await asyncio.to_thread(in_path.write_bytes, image)
            proc = await asyncio.create_subprocess_exec(
                self._python,
                "-u",
                str(self._script),
                str(in_path),
                "-o",
                str(out_path),
                *build_args(options),
                "--report",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=tmpdir,
            )
            stdout_lines: list[str] = []
            stderr_tail = b""

            async def read_stdout() -> None:
                assert proc.stdout is not None
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    stdout_lines.append(line)
                    progress = parse_progress(line)
                    if progress is not None:
                        on_progress(*progress)

            async def read_stderr() -> None:
                nonlocal stderr_tail
                assert proc.stderr is not None
                while chunk := await proc.stderr.read(4096):
                    stderr_tail = (stderr_tail + chunk)[-_STDERR_TAIL_BYTES:]

            try:
                try:
                    async with asyncio.timeout(self._timeout_s):
                        await asyncio.gather(read_stdout(), read_stderr())
                        await proc.wait()
                except TimeoutError:
                    await _kill(proc)
                    raise VectorizeTimeout(f"Vectorising took longer than {self._timeout_s:g} s.") from None
            finally:
                await _kill(proc)  # covers cancellation and a raising on_progress

            stderr_text = stderr_tail.decode("utf-8", errors="replace")
            unreadable = "Could not read image" in stderr_text
            if proc.returncode != 0 or unreadable or not _has_output(out_path):
                log.error("vectorizer_failed", returncode=proc.returncode, stderr_tail=stderr_text)
                if unreadable:
                    raise VectorizeFailed("The image could not be read by the vectoriser.")
                raise VectorizeFailed("The vectoriser failed on this image.")

            svg = await asyncio.to_thread(out_path.read_text, "utf-8")
        layers = parse_summary(stdout_lines)
        if not layers:
            log.warning("vectorizer_summary_missing")
        accuracy = parse_accuracy(stdout_lines)
        if accuracy is None:
            log.warning("vectorizer_accuracy_missing")
        return VectorOutput(svg=svg, layers=layers, accuracy=accuracy)


def _has_output(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


async def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
