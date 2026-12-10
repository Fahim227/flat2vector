import structlog
from pydantic import SecretStr

from app import container
from app.features.sketch_jobs.adapters.fake import FakeSketchGenerator
from app.features.sketch_jobs.adapters.gemini import GeminiSketchGenerator
from app.shared.config import Settings


def test_no_key_means_the_fake_and_a_warning(test_settings: Settings) -> None:
    with structlog.testing.capture_logs() as logs:
        generator, cost = container.build_sketch_generator(test_settings)
    assert isinstance(generator, FakeSketchGenerator)
    assert cost == 0.0
    assert [e["event"] for e in logs] == ["sketch_generator_fake"]


def test_a_key_means_gemini_with_the_configured_price(test_settings: Settings) -> None:
    # the SDK client is built lazily: no network
    settings = test_settings.model_copy(
        update={"gemini_api_key": SecretStr("k"), "ai_cost_per_image_usd": 0.05}
    )
    generator, cost = container.build_sketch_generator(settings)
    assert isinstance(generator, GeminiSketchGenerator)
    assert cost == 0.05


async def test_an_unknown_style_returns_a_malformed_outcome_without_building_anything() -> None:
    out = await container.run_sketch_style("job_x", "sepia", attempt=1, final=False)
    assert out == {
        "style": "sepia",
        "ok": False,
        "option_id": None,
        "error": "internal_error",
        "calls": 0,
        "retry": False,
    }
