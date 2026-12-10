import asyncio
from typing import Any, Self

import structlog
from google import genai
from google.genai import errors, types

from app.features.sketch_jobs.domain import (
    AiRefused,
    AiRequestRejected,
    AiTimeout,
    AiUnavailable,
    SketchStyle,
)

log = structlog.get_logger(__name__)

GEMINI_TIMEOUT_S = 60.0
_TIMEOUT_MARGIN_S = 5.0  # our asyncio guard sits just above the SDK's own HTTP timeout

_BLOCK_MARKERS = ("SAFETY", "PROHIBITED", "BLOCKLIST", "SPII")

# google-genai uses httpx2 (a hard dependency) or httpx (when only that is installed). Either can
# raise its own timeout / transport errors, and neither is guaranteed to be importable.
_TIMEOUT_ERRORS: list[type[BaseException]] = []
_TRANSPORT_ERRORS: list[type[BaseException]] = []
for _module_name in ("httpx2", "httpx"):
    try:
        _module = __import__(_module_name)
    except ImportError:  # pragma: no cover - depends on the environment
        continue
    _TIMEOUT_ERRORS.append(_module.TimeoutException)
    _TRANSPORT_ERRORS.append(_module.TransportError)
_HTTP_TIMEOUTS = tuple(_TIMEOUT_ERRORS)
_HTTP_TRANSPORT = tuple(_TRANSPORT_ERRORS)

_TIMEOUT_MESSAGE = "The AI service took too long to answer."


class GeminiSketchGenerator:
    """Thin wrapper over the google-genai async client. The only module that imports the SDK."""

    def __init__(self, client: Any, model: str, timeout_s: float = GEMINI_TIMEOUT_S) -> None:
        self._client = client
        self._model = model
        self._timeout_s = timeout_s

    @classmethod
    def from_api_key(cls, api_key: str, model: str, timeout_s: float = GEMINI_TIMEOUT_S) -> Self:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(timeout_s * 1000),  # milliseconds
                retry_options=types.HttpRetryOptions(attempts=1),  # retries are Celery's job
            ),
        )
        return cls(client, model, timeout_s)

    async def aclose(self) -> None:
        close = getattr(getattr(self._client, "aio", None), "aclose", None)
        if close is not None:
            await close()

    async def generate(self, image: bytes, mime_type: str, style: SketchStyle, prompt: str) -> bytes:
        try:
            async with asyncio.timeout(self._timeout_s + _TIMEOUT_MARGIN_S):
                response = await self._client.aio.models.generate_content(
                    model=self._model,
                    contents=[types.Part.from_bytes(data=image, mime_type=mime_type), prompt],
                    config=types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]),
                )
        except TimeoutError as exc:
            raise AiTimeout(_TIMEOUT_MESSAGE) from exc
        except errors.APIError as exc:
            code = exc.code
            if code in (408, 504):
                raise AiTimeout(_TIMEOUT_MESSAGE) from exc
            if code in (429, 500, 502, 503):
                raise AiUnavailable(f"The AI service answered {code}.") from exc
            raise AiRequestRejected(f"The AI service rejected the request ({code}).") from exc
        except _HTTP_TIMEOUTS as exc:
            raise AiTimeout(_TIMEOUT_MESSAGE) from exc
        except _HTTP_TRANSPORT as exc:
            raise AiUnavailable("Could not reach the AI service.") from exc

        text_parts = 0
        for candidate in response.candidates or []:
            for part in (candidate.content.parts if candidate.content else None) or []:
                inline = part.inline_data
                if inline is not None and inline.data:
                    log.info(
                        "ai_image_generated",
                        style=style.value,
                        model=self._model,
                        bytes=len(inline.data),
                        mime_type=inline.mime_type,
                    )
                    return bytes(inline.data)
                if part.text:
                    text_parts += 1

        reason = "NO_IMAGE"
        feedback = response.prompt_feedback
        first = (response.candidates or [None])[0]
        if feedback is not None and feedback.block_reason is not None:
            reason = feedback.block_reason.name
        elif first is not None and first.finish_reason is not None:
            reason = first.finish_reason.name
        log.warning("ai_no_image", style=style.value, reason=reason, text_parts=text_parts)
        if any(marker in reason for marker in _BLOCK_MARKERS):
            raise AiRefused("The AI safety filter blocked this image.")
        raise AiRefused("The AI did not return an image.")
