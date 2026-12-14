from prometheus_client import Counter

from app.features.sketch_jobs.domain import SketchGenerationError, SketchStyle
from app.features.sketch_jobs.ports import SketchGenerator

GENERATOR_CALLS = Counter(
    "gemini_calls_total",
    "Image generation calls, by outcome (ok, an ai_* error code, or error)",
    ["outcome"],
)
OUTCOMES = ("ok", "ai_refused", "ai_unavailable", "ai_timeout", "ai_request_rejected", "error")


def init_series() -> None:
    """Create every outcome series at 0 (see the job metrics' init_series)."""
    for outcome in OUTCOMES:
        GENERATOR_CALLS.labels(outcome)


class MeteredSketchGenerator:
    """Counts every call of the wrapped generator (Gemini, or the fake in dev) by outcome."""

    def __init__(self, inner: SketchGenerator) -> None:
        self._inner = inner

    async def generate(self, image: bytes, mime_type: str, style: SketchStyle, prompt: str) -> bytes:
        try:
            result = await self._inner.generate(image, mime_type, style, prompt)
        except SketchGenerationError as exc:
            GENERATOR_CALLS.labels(exc.code if exc.code in OUTCOMES else "error").inc()
            raise
        except BaseException:
            GENERATOR_CALLS.labels("error").inc()
            raise
        GENERATOR_CALLS.labels("ok").inc()
        return result

    async def aclose(self) -> None:
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            await close()
