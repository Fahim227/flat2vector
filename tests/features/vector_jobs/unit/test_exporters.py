import io
import stat
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from structlog.testing import capture_logs

from app.features.vector_jobs.adapters.exporters import (
    EpsExporter,
    ExporterRegistry,
    PdfExporter,
    PngExporter,
    SvgExporter,
    ZipExporter,
    default_registry,
)
from app.features.vector_jobs.domain import (
    ALL_FORMATS,
    ExportFailed,
    ExportFormat,
    ExportInput,
    Layer,
    UnsupportedFormat,
)

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 200 100">'
    '<path d="M10 10 L190 10" stroke="black" stroke-dasharray="4 2" fill="none"/>'
    '<path d="M20 30 L80 30 L50 80 Z" fill="#336699"/></svg>'
)
JOB_ID = "job_" + "1".zfill(22)


def _input(
    svg: str = SVG,
    files: dict[ExportFormat, bytes] | None = None,
    layers: tuple[Layer, ...] = (Layer("Outer lines", 2), Layer("Seams", 125)),
    garments: int | None = 2,
    accuracy: float | None = 0.999,
) -> ExportInput:
    return ExportInput(JOB_ID, svg, layers, garments, accuracy, files or {})


def test_svg() -> None:
    assert SvgExporter().export(_input()) == SVG.encode("utf-8")


def test_pdf_and_eps_magic() -> None:
    assert PdfExporter().export(_input()).startswith(b"%PDF")
    assert EpsExporter().export(_input()).startswith(b"%!PS-Adobe")


def test_png_is_2x_with_white_opaque_background() -> None:
    png = PngExporter().export(_input())
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    assert image.size == (400, 200)
    assert image.getpixel((399, 199)) == (255, 255, 255, 255)


def test_png_is_capped() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="3000px" height="100px">'
        '<rect width="5" height="5"/></svg>'
    )
    image = Image.open(io.BytesIO(PngExporter().export(_input(svg))))
    assert image.size[0] == 4096


def test_png_without_parsable_size_uses_default_scale() -> None:
    svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 50 20"><rect width="5" height="5"/></svg>'
    image = Image.open(io.BytesIO(PngExporter().export(_input(svg))))
    assert image.size == (100, 40)


def test_content_types() -> None:
    registry = default_registry()
    assert {f: registry.get(f).content_type for f in ALL_FORMATS} == {
        ExportFormat.SVG: "image/svg+xml",
        ExportFormat.PDF: "application/pdf",
        ExportFormat.EPS: "application/postscript",
        ExportFormat.PNG: "image/png",
        ExportFormat.ZIP: "application/zip",
    }


def test_eps_missing_pdftops() -> None:
    with pytest.raises(ExportFailed) as exc_info:
        EpsExporter(pdftops="/nonexistent/pdftops").export(_input())
    assert exc_info.value.message == "Could not create the EPS file."


def test_eps_failing_pdftops(tmp_path: Path) -> None:
    fake = tmp_path / "pdftops"
    fake.write_text("#!/bin/sh\necho boom >&2\nexit 1\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    with pytest.raises(ExportFailed):
        EpsExporter(pdftops=str(fake)).export(_input())


def test_eps_pdftops_without_output(tmp_path: Path) -> None:
    fake = tmp_path / "pdftops"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    with pytest.raises(ExportFailed):
        EpsExporter(pdftops=str(fake)).export(_input())


def test_malformed_svg_fails_cleanly() -> None:
    with capture_logs() as logs, pytest.raises(ExportFailed) as exc_info:
        PdfExporter().export(_input("<svg"))
    assert exc_info.value.message == "Could not create the PDF file."
    assert [(e["event"], e["format"]) for e in logs] == [("export_failed", "pdf")]
    with capture_logs(), pytest.raises(ExportFailed):
        PngExporter().export(_input("<svg"))


def _names(data: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


def test_zip_with_files_and_readme() -> None:
    files = {ExportFormat.PDF: b"pdf-bytes", ExportFormat.SVG: b"svg-bytes"}
    data = ZipExporter().export(_input(files=files))
    assert data.startswith(b"PK")
    assert _names(data) == [f"{JOB_ID}.svg", f"{JOB_ID}.pdf", "README.txt"]
    archive = zipfile.ZipFile(io.BytesIO(data))
    assert archive.read(f"{JOB_ID}.pdf") == b"pdf-bytes"
    readme = archive.read("README.txt").decode("utf-8")
    assert readme == (
        f"Flat to Vector - job {JOB_ID}\n"
        "\n"
        "Files\n"
        f"  {JOB_ID}.svg  Layered SVG - use this file for editing; Illustrator shows its layers\n"
        f"  {JOB_ID}.pdf  PDF - editable paths, without layer names\n"
        "\n"
        "Layers\n"
        "  Outer lines: 2\n"
        "  Seams: 125\n"
        "\n"
        "Garments: 2\n"
        "Line accuracy (F1): 99.9%\n"
    )
    assert ".eps" not in readme


def test_zip_only_holds_the_svg() -> None:
    data = ZipExporter().export(_input())
    assert _names(data) == [f"{JOB_ID}.svg", "README.txt"]
    assert zipfile.ZipFile(io.BytesIO(data)).read(f"{JOB_ID}.svg") == SVG.encode("utf-8")


def test_zip_readme_without_layers_garments_or_accuracy() -> None:
    data = ZipExporter().export(_input(layers=(), garments=None, accuracy=None))
    readme = zipfile.ZipFile(io.BytesIO(data)).read("README.txt").decode("utf-8")
    assert "  (none reported)" in readme
    assert "Garments" not in readme
    assert "Line accuracy" not in readme


def test_registry_get_all_five() -> None:
    registry = default_registry()
    for fmt in ALL_FORMATS:
        assert registry.get(fmt).format is fmt


def test_registry_unsupported_and_duplicate() -> None:
    registry = ExporterRegistry([SvgExporter()])
    with pytest.raises(UnsupportedFormat):
        registry.get(ExportFormat.PDF)
    with pytest.raises(ValueError):
        ExporterRegistry([SvgExporter(), SvgExporter()])
