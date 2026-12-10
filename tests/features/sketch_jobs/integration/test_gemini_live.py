"""One real Gemini call. Skipped unless RUN_LIVE_AI=1 and GEMINI_API_KEY is set. Costs money."""

import os
from pathlib import Path

import pytest

from app.features.sketch_jobs.adapters.gemini import GeminiSketchGenerator
from app.features.sketch_jobs.domain import GarmentType, SketchStyle
from app.features.sketch_jobs.imaging import normalise_sketch, prepare_photo
from app.features.sketch_jobs.prompt import PromptBuilder

pytestmark = pytest.mark.live

PHOTO = Path(__file__).resolve().parents[3] / "fixtures" / "kinds" / "flat" / "jacket_1.jpeg"


@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_AI") != "1" or not os.environ.get("GEMINI_API_KEY"),
    reason="needs RUN_LIVE_AI=1 and GEMINI_API_KEY",
)
async def test_one_real_generation() -> None:
    generator = GeminiSketchGenerator.from_api_key(
        os.environ["GEMINI_API_KEY"], os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-image")
    )
    try:
        prompt = PromptBuilder().build(SketchStyle.TECHNICAL, GarmentType.JACKET)
        raw = await generator.generate(
            prepare_photo(PHOTO.read_bytes()), "image/jpeg", SketchStyle.TECHNICAL, prompt
        )
    finally:
        await generator.aclose()
    assert normalise_sketch(raw).width == 1024
