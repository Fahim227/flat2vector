from pathlib import Path

import pytest

from app.features.sketch_jobs.domain import ALL_STYLES, GarmentType, SketchStyle
from app.features.sketch_jobs.prompt import GARMENT_LINES, PROMPTS_DIR, PromptBuilder

SNAPSHOT = Path(__file__).parent / "snapshots" / "technical_jacket.txt"


def test_snapshot() -> None:
    built = PromptBuilder().build(SketchStyle.TECHNICAL, GarmentType.JACKET)
    assert built == SNAPSHOT.read_text(encoding="utf-8")


@pytest.mark.parametrize("style", ALL_STYLES)
@pytest.mark.parametrize("garment", list(GarmentType))
def test_every_combination_has_three_blocks(style: SketchStyle, garment: GarmentType) -> None:
    builder = PromptBuilder()
    built = builder.build(style, garment)
    base, garment_line, modifier = built.rsplit("\n\n", 2)
    assert garment_line == GARMENT_LINES[garment]
    assert modifier.startswith(f"Style: {style.value}.")
    assert base.startswith("Redraw the garment")
    assert "{" not in built
    assert "}" not in built
    assert built == built.rstrip()
    assert all(line == line.rstrip() for line in built.splitlines())


def test_version() -> None:
    assert PromptBuilder().version == "technical_flat_v1"


def test_missing_style_file_fails_at_construction(tmp_path: Path) -> None:
    for f in PROMPTS_DIR.glob("*.txt"):
        if f.name != "style_bold.txt":
            (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        PromptBuilder(tmp_path)
