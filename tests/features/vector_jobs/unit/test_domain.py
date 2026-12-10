import pytest

from app.features.vector_jobs.domain import (
    ALL_FORMATS,
    ExportFormat,
    Layer,
    VectorOptions,
    VectorOutput,
    build_result,
    export_order,
    layer_summary,
)


def test_defaults() -> None:
    options = VectorOptions()
    assert (options.detect_stitching, options.separate_hardware, options.keep_line_weights) == (
        True,
        True,
        False,
    )
    assert options.formats == ALL_FORMATS
    assert [f.value for f in ALL_FORMATS] == ["svg", "pdf", "eps", "png", "zip"]


@pytest.mark.parametrize(
    "formats",
    [(), (ExportFormat.SVG, ExportFormat.SVG), ("svg",)],
)
def test_invalid_formats(formats: tuple[ExportFormat, ...]) -> None:
    with pytest.raises(ValueError):
        VectorOptions(formats=formats)


def test_params_round_trip() -> None:
    options = VectorOptions(
        detect_stitching=False,
        separate_hardware=False,
        keep_line_weights=True,
        formats=(ExportFormat.ZIP, ExportFormat.SVG),
    )
    params = options.to_params()
    assert params == {
        "detect_stitching": False,
        "separate_hardware": False,
        "keep_line_weights": True,
        "formats": ["zip", "svg"],
    }
    assert VectorOptions.from_params(params) == options


def test_from_params_missing_values_use_defaults() -> None:
    assert VectorOptions.from_params(None) == VectorOptions()
    assert VectorOptions.from_params({}) == VectorOptions()
    assert VectorOptions.from_params({"detect_stitching": False}) == VectorOptions(detect_stitching=False)
    assert VectorOptions.from_params({"formats": ["pdf"]}) == VectorOptions(formats=(ExportFormat.PDF,))


def test_export_order_is_canonical_with_zip_last() -> None:
    shuffled = [ExportFormat.ZIP, ExportFormat.PNG, ExportFormat.SVG, ExportFormat.EPS, ExportFormat.PDF]
    assert export_order(shuffled) == list(ALL_FORMATS)
    assert export_order([ExportFormat.ZIP, ExportFormat.SVG]) == [ExportFormat.SVG, ExportFormat.ZIP]


def test_layer_summary_order_names_and_skips() -> None:
    counts = {
        "hardware": 6,
        "zippers": 1,
        "fills": 0,
        "stitch_rows": 108,
        "fine_lines": 58,
        "seams": 126,
        "outlines": 24,
        "garments": 2,
    }
    assert layer_summary(counts) == (
        Layer("Outer lines", 2),
        Layer("Outlines", 24),
        Layer("Seams", 126),
        Layer("Fine lines", 58),
        Layer("Stitching", 108),
        Layer("Zippers", 1),
        Layer("Buttons", 6),
    )
    assert layer_summary({"seams": 3}) == (Layer("Seams", 3),)
    assert layer_summary({}) == ()


def test_build_result() -> None:
    files = {ExportFormat.SVG: "k.svg", ExportFormat.ZIP: "k.zip"}
    out = VectorOutput(svg="<svg/>", layers={"garments": 2, "seams": 5, "fills": 0}, accuracy=0.999)
    assert build_result(files, out) == {
        "files": {"svg": "k.svg", "zip": "k.zip"},
        "garments": 2,
        "layers": [{"name": "Outer lines", "paths": 2}, {"name": "Seams", "paths": 5}],
        "accuracy": {"line_f1": 0.999},
    }
    bare = build_result({}, VectorOutput(svg="", layers={}, accuracy=None))
    assert bare == {"files": {}, "garments": None, "layers": [], "accuracy": None}
