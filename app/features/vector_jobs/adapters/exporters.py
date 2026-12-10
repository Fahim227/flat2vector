import io
import re
import subprocess
import tempfile
import zipfile
from collections.abc import Iterable
from pathlib import Path

import structlog

from app.features.vector_jobs.domain import (
    ExportFailed,
    ExportFormat,
    ExportInput,
    UnsupportedFormat,
    export_order,
)
from app.features.vector_jobs.ports import Exporter

log = structlog.get_logger(__name__)

PNG_MAX_SIDE = 4096
PNG_SCALE = 2.0
EPS_TIMEOUT_S = 30.0

_SVG_TAG_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE)
_NUMBER = r"([0-9]*\.?[0-9]+)(?:px)?"
_WIDTH_RE = re.compile(rf"""\swidth\s*=\s*["']\s*{_NUMBER}\s*["']""")
_HEIGHT_RE = re.compile(rf"""\sheight\s*=\s*["']\s*{_NUMBER}\s*["']""")

_FILE_DESCRIPTIONS: dict[ExportFormat, str] = {
    ExportFormat.SVG: "Layered SVG - use this file for editing; Illustrator shows its layers",
    ExportFormat.PDF: "PDF - editable paths, without layer names",
    ExportFormat.EPS: "EPS - editable paths, without layer names",
    ExportFormat.PNG: "PNG preview",
}


def _fail(fmt: ExportFormat, **extra: object) -> ExportFailed:
    log.error("export_failed", format=fmt.value, **extra)
    return ExportFailed(f"Could not create the {fmt.value.upper()} file.")


def _svg_bytes(data: ExportInput) -> bytes:
    return data.svg.encode("utf-8")


def _svg_to_pdf(data: ExportInput) -> bytes:
    import cairosvg  # lazy: the API process and test collection never load libcairo

    pdf: bytes = cairosvg.svg2pdf(bytestring=_svg_bytes(data), unsafe=False)
    return pdf


class SvgExporter:
    format = ExportFormat.SVG
    content_type = "image/svg+xml"

    def export(self, data: ExportInput) -> bytes:
        return _svg_bytes(data)


class PdfExporter:
    format = ExportFormat.PDF
    content_type = "application/pdf"

    def export(self, data: ExportInput) -> bytes:
        try:
            return _svg_to_pdf(data)
        except Exception:
            raise _fail(self.format, exc_info=True) from None


class EpsExporter:
    format = ExportFormat.EPS
    content_type = "application/postscript"

    def __init__(self, pdftops: str = "pdftops", timeout_s: float = EPS_TIMEOUT_S) -> None:
        self._pdftops = pdftops
        self._timeout_s = timeout_s

    def export(self, data: ExportInput) -> bytes:
        try:
            pdf = _svg_to_pdf(data)
        except Exception:
            raise _fail(self.format, exc_info=True) from None
        with tempfile.TemporaryDirectory(prefix="f2v-eps-") as tmp:
            in_pdf = Path(tmp) / "in.pdf"
            out_eps = Path(tmp) / "out.eps"
            try:
                in_pdf.write_bytes(pdf)
                proc = subprocess.run(
                    [self._pdftops, "-eps", str(in_pdf), str(out_eps)],
                    capture_output=True,
                    timeout=self._timeout_s,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                raise _fail(self.format, exc_info=True) from None
            if proc.returncode != 0 or not out_eps.is_file() or out_eps.stat().st_size == 0:
                stderr_tail = proc.stderr[-2048:].decode("utf-8", errors="replace")
                raise _fail(self.format, returncode=proc.returncode, stderr_tail=stderr_tail)
            return out_eps.read_bytes()


def _svg_size(svg: str) -> tuple[float, float] | None:
    tag = _SVG_TAG_RE.search(svg)
    if tag is None:
        return None
    width = _WIDTH_RE.search(tag.group(0))
    height = _HEIGHT_RE.search(tag.group(0))
    if width is None or height is None:
        return None
    return float(width.group(1)), float(height.group(1))


class PngExporter:
    format = ExportFormat.PNG
    content_type = "image/png"

    def __init__(self, max_side: int = PNG_MAX_SIDE) -> None:
        self._max_side = max_side

    def export(self, data: ExportInput) -> bytes:
        try:
            import cairosvg

            scale = PNG_SCALE
            size = _svg_size(data.svg)
            if size is not None and max(size) > 0:
                scale = min(PNG_SCALE, self._max_side / max(size))
            png: bytes = cairosvg.svg2png(
                bytestring=_svg_bytes(data), scale=scale, background_color="white", unsafe=False
            )
            return png
        except Exception:
            raise _fail(self.format, exc_info=True) from None


class ZipExporter:
    format = ExportFormat.ZIP
    content_type = "application/zip"

    def export(self, data: ExportInput) -> bytes:
        try:
            buffer = io.BytesIO()
            entries: list[tuple[ExportFormat, bytes]] = [
                (fmt, data.files[fmt]) for fmt in export_order(data.files)
            ]
            if not entries:
                entries = [(ExportFormat.SVG, _svg_bytes(data))]
            with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
                for fmt, payload in entries:
                    archive.writestr(f"{data.job_id}.{fmt.value}", payload)
                archive.writestr("README.txt", _readme(data, [fmt for fmt, _ in entries]).encode("utf-8"))
            return buffer.getvalue()
        except Exception:
            raise _fail(self.format, exc_info=True) from None


def _readme(data: ExportInput, formats: list[ExportFormat]) -> str:
    lines = [f"Flat to Vector - job {data.job_id}", "", "Files"]
    lines += [f"  {data.job_id}.{fmt.value}  {_FILE_DESCRIPTIONS[fmt]}" for fmt in formats]
    lines += ["", "Layers"]
    if data.layers:
        lines += [f"  {layer.name}: {layer.paths}" for layer in data.layers]
    else:
        lines.append("  (none reported)")
    lines.append("")
    if data.garments is not None:
        lines.append(f"Garments: {data.garments}")
    if data.accuracy is not None:
        lines.append(f"Line accuracy (F1): {data.accuracy * 100:.1f}%")
    return "\n".join(lines) + "\n"


class ExporterRegistry:
    def __init__(self, exporters: Iterable[Exporter]) -> None:
        self._by_format: dict[ExportFormat, Exporter] = {}
        for exporter in exporters:
            if exporter.format in self._by_format:
                raise ValueError(f"Duplicate exporter for format '{exporter.format}'")
            self._by_format[exporter.format] = exporter

    def get(self, fmt: ExportFormat) -> Exporter:
        try:
            return self._by_format[fmt]
        except KeyError:
            raise UnsupportedFormat(f"No exporter for format '{fmt}'.") from None


def default_registry() -> ExporterRegistry:
    return ExporterRegistry([SvgExporter(), PdfExporter(), EpsExporter(), PngExporter(), ZipExporter()])
