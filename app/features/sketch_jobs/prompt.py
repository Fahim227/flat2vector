from collections.abc import Mapping
from pathlib import Path

from app.features.sketch_jobs.domain import ALL_STYLES, PROMPT_VERSION, GarmentType, SketchStyle

PROMPTS_DIR = Path(__file__).parent / "prompts"

GARMENT_LINES: Mapping[GarmentType, str] = {
    GarmentType.AUTO: "Garment type: identify it from the photo.",
    GarmentType.POLO: "Garment type: polo shirt.",
    GarmentType.T_SHIRT: "Garment type: T-shirt.",
    GarmentType.SHIRT: "Garment type: shirt.",
    GarmentType.TROUSERS: "Garment type: trousers.",
    GarmentType.JACKET: "Garment type: jacket.",
}


class PromptBuilder:
    """Builds the generation prompt from the versioned text files. Never log what it returns."""

    version: str = PROMPT_VERSION

    def __init__(self, directory: Path = PROMPTS_DIR) -> None:
        self._base = (directory / f"{PROMPT_VERSION}.txt").read_text(encoding="utf-8").strip()
        self._modifiers: dict[SketchStyle, str] = {
            style: (directory / f"style_{style.value}.txt").read_text(encoding="utf-8").strip()
            for style in ALL_STYLES
        }

    def build(self, style: SketchStyle, garment: GarmentType) -> str:
        return "\n\n".join([self._base, GARMENT_LINES[garment], self._modifiers[style]])
