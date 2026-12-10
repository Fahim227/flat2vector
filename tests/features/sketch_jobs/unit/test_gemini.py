import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import httpx2
import pytest
import structlog
from google.genai import errors, types

from app.features.sketch_jobs.adapters import gemini
from app.features.sketch_jobs.adapters.gemini import GeminiSketchGenerator
from app.features.sketch_jobs.domain import (
    AiRefused,
    AiRequestRejected,
    AiTimeout,
    AiUnavailable,
    SketchStyle,
)

PROMPT = "PROMPT-TEXT-MUST-NOT-BE-LOGGED"
API_KEY = "API-KEY-MUST-NOT-BE-LOGGED"
PNG = b"\x89PNG-fake-bytes"


def _reply(data: dict[str, Any]) -> types.GenerateContentResponse:
    return types.GenerateContentResponse.model_validate(data)


def _image(data: bytes = PNG) -> dict[str, Any]:
    return {"inline_data": {"data": data, "mime_type": "image/png"}}


def _candidate(parts: list[dict[str, Any]], finish: str = "STOP") -> dict[str, Any]:
    return {"candidates": [{"content": {"parts": parts}, "finish_reason": finish}]}


class StubModels:
    def __init__(self, result: Any = None, raises: BaseException | None = None, sleep_s: float = 0) -> None:
        self.result = result
        self.raises = raises
        self.sleep_s = sleep_s
        self.calls: list[dict[str, Any]] = []

    async def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.sleep_s:
            await asyncio.sleep(self.sleep_s)
        if self.raises is not None:
            raise self.raises
        return self.result


def _gen(models: StubModels, timeout_s: float = 60.0) -> GeminiSketchGenerator:
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return GeminiSketchGenerator(client, "model-x", timeout_s)


async def _call(gen: GeminiSketchGenerator) -> bytes:
    return await gen.generate(b"jpeg-bytes", "image/jpeg", SketchStyle.TECHNICAL, PROMPT)


async def test_image_reply_returns_bytes_and_sends_the_expected_request() -> None:
    models = StubModels(_reply(_candidate([_image()])))
    assert await _call(_gen(models)) == PNG
    (kwargs,) = models.calls
    assert kwargs["model"] == "model-x"
    part, prompt = kwargs["contents"]
    assert part.inline_data.data == b"jpeg-bytes"
    assert part.inline_data.mime_type == "image/jpeg"
    assert prompt == PROMPT
    assert kwargs["config"].response_modalities == ["TEXT", "IMAGE"]


async def test_text_then_image_uses_the_image() -> None:
    models = StubModels(_reply(_candidate([{"text": "here you go"}, _image()])))
    assert await _call(_gen(models)) == PNG


async def test_two_images_use_the_first() -> None:
    models = StubModels(_reply(_candidate([_image(b"first"), _image(b"second")])))
    assert await _call(_gen(models)) == b"first"


async def test_text_only_reply_is_refused() -> None:
    models = StubModels(_reply(_candidate([{"text": "I cannot"}])))
    with pytest.raises(AiRefused, match="did not return an image") as info:
        await _call(_gen(models))
    assert info.value.retryable is False


async def test_prompt_feedback_block_is_a_safety_refusal() -> None:
    models = StubModels(_reply({"prompt_feedback": {"block_reason": "SAFETY"}}))
    with pytest.raises(AiRefused, match="safety"):
        await _call(_gen(models))


async def test_image_safety_finish_reason_is_a_safety_refusal() -> None:
    models = StubModels(_reply({"candidates": [{"finish_reason": "IMAGE_SAFETY"}]}))
    with pytest.raises(AiRefused, match="safety"):
        await _call(_gen(models))


async def test_no_candidates_is_refused() -> None:
    models = StubModels(_reply({}))
    with pytest.raises(AiRefused, match="did not return an image"):
        await _call(_gen(models))


async def test_empty_image_data_does_not_count() -> None:
    models = StubModels(_reply(_candidate([{"inline_data": {"data": b"", "mime_type": "image/png"}}])))
    with pytest.raises(AiRefused):
        await _call(_gen(models))


def _api_error(cls: type[errors.APIError], code: int) -> errors.APIError:
    return cls(code, {"error": {"code": code, "message": "m", "status": "S"}})


@pytest.mark.parametrize(
    ("error", "expected", "retryable"),
    [
        (_api_error(errors.ClientError, 429), AiUnavailable, True),
        (_api_error(errors.ServerError, 500), AiUnavailable, True),
        (_api_error(errors.ServerError, 502), AiUnavailable, True),
        (_api_error(errors.ServerError, 503), AiUnavailable, True),
        (_api_error(errors.ServerError, 504), AiTimeout, True),
        (_api_error(errors.ClientError, 408), AiTimeout, True),
        (_api_error(errors.APIError, 504), AiTimeout, True),
        (_api_error(errors.ClientError, 400), AiRequestRejected, False),
        (_api_error(errors.ClientError, 401), AiRequestRejected, False),
        (_api_error(errors.ClientError, 403), AiRequestRejected, False),
        (_api_error(errors.ClientError, 404), AiRequestRejected, False),
        (httpx.ReadTimeout("slow"), AiTimeout, True),
        (httpx2.ReadTimeout("slow"), AiTimeout, True),
        (httpx.ConnectError("down"), AiUnavailable, True),
        (httpx2.ConnectError("down"), AiUnavailable, True),
    ],
)
async def test_error_mapping(error: BaseException, expected: type[Exception], retryable: bool) -> None:
    with pytest.raises(expected) as info:
        await _call(_gen(StubModels(raises=error)))
    assert type(info.value) is expected
    assert info.value.retryable is retryable  # type: ignore[attr-defined]
    assert info.value.__cause__ is error


async def test_timeout_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini, "_TIMEOUT_MARGIN_S", 0)
    with pytest.raises(AiTimeout):
        await _call(_gen(StubModels(sleep_s=1), timeout_s=0.01))


async def test_unexpected_errors_propagate() -> None:
    with pytest.raises(ValueError, match="boom"):
        await _call(_gen(StubModels(raises=ValueError("boom"))))


async def test_logs_never_contain_the_prompt_or_key() -> None:
    gen = GeminiSketchGenerator.from_api_key(API_KEY, "m")
    gen._client = SimpleNamespace(  # swap the real SDK client for the stub; the key stays inside the SDK
        aio=SimpleNamespace(models=StubModels(_reply(_candidate([{"text": PROMPT}, _image()]))))
    )
    refusing = _gen(StubModels(_reply(_candidate([{"text": PROMPT}]))))
    with structlog.testing.capture_logs() as logs:
        await _call(gen)
        with pytest.raises(AiRefused):
            await _call(refusing)
    assert {entry["event"] for entry in logs} == {"ai_image_generated", "ai_no_image"}
    assert PROMPT not in repr(logs)
    assert API_KEY not in repr(logs)
    no_image = next(e for e in logs if e["event"] == "ai_no_image")
    assert no_image["text_parts"] == 1
    assert no_image["reason"] == "STOP"


def test_from_api_key_builds_without_network() -> None:
    gen = GeminiSketchGenerator.from_api_key("k", "m")
    assert isinstance(gen, GeminiSketchGenerator)


async def test_aclose_closes_the_sdk_client() -> None:
    closed: list[bool] = []

    async def aclose() -> None:
        closed.append(True)

    await GeminiSketchGenerator(SimpleNamespace(aio=SimpleNamespace(aclose=aclose)), "m").aclose()
    await GeminiSketchGenerator(SimpleNamespace(), "m").aclose()  # no aio.aclose: nothing happens
    assert closed == [True]
