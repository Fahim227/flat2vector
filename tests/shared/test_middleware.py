import io
import json
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from app.shared.config import Settings
from app.shared.http.middleware import BodySizeLimitMiddleware, RequestIdMiddleware, _BodyTooLarge
from app.shared.logging import configure_logging, request_id
from tests.fakes import FakeCheck, SequenceIds

MakeApp = Callable[..., FastAPI]
ClientFor = Callable[..., httpx.AsyncClient]

GENERATED = re.compile(r"^req_[0-9A-Za-z]{22}$")


def _server_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    """Parsed log lines emitted server-side (the test HTTP client's own lines are excluded)."""
    parsed = [json.loads(ln) for ln in stream.getvalue().splitlines() if ln.strip()]
    return [ln for ln in parsed if not ln["logger"].startswith(("httpx", "httpcore"))]


def _ok() -> list[FakeCheck]:
    return [FakeCheck("database")]


async def test_echoes_given_request_id(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_ok())).get("/healthz", headers={"X-Request-Id": "abc"})
    assert r.headers["x-request-id"] == "abc"


async def test_every_log_line_for_request_carries_request_id(
    make_app: MakeApp, client_for: ClientFor, test_settings: Settings
) -> None:
    stream = io.StringIO()
    app = make_app(_ok())
    configure_logging(test_settings, stream=stream)
    r = await client_for(app).get("/healthz", headers={"X-Request-Id": "abc"})
    assert r.status_code == 200
    lines = _server_lines(stream)
    assert len(lines) >= 1
    assert all(ln["request_id"] == "abc" for ln in lines)
    assert lines[-1]["event"] == "http_request"
    assert lines[-1]["status_code"] == 200


async def test_generates_id_when_absent(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_ok())).get("/healthz")
    assert GENERATED.match(r.headers["x-request-id"])


@pytest.mark.parametrize("bad", ["a" * 129, "a b", "é", ""])
async def test_replaces_invalid_id(bad: str, make_app: MakeApp, client_for: ClientFor) -> None:
    client = client_for(make_app(_ok()))
    r = await client.get("/healthz", headers=[(b"x-request-id", bad.encode("utf-8"))])
    assert r.status_code == 200
    assert GENERATED.match(r.headers["x-request-id"])


async def test_request_id_does_not_leak_between_requests(
    make_app: MakeApp, client_for: ClientFor, test_settings: Settings
) -> None:
    stream = io.StringIO()
    app = make_app(_ok())
    configure_logging(test_settings, stream=stream)
    client = client_for(app)
    await client.get("/healthz", headers={"X-Request-Id": "first"})
    await client.get("/healthz", headers={"X-Request-Id": "second"})
    ids = [ln["request_id"] for ln in _server_lines(stream)]
    assert ids == ["first", "second"]


async def test_request_id_on_503_response_and_body(make_app: MakeApp, client_for: ClientFor) -> None:
    app = make_app(
        [
            FakeCheck("database", healthy=False),
            FakeCheck("redis"),
            FakeCheck("storage"),
            FakeCheck("worker"),
        ]
    )
    r = await client_for(app).get("/readyz", headers={"X-Request-Id": "rid-1"})
    assert r.status_code == 503
    assert r.headers["x-request-id"] == "rid-1"
    assert r.json()["request_id"] == "rid-1"


async def test_non_http_scope_passes_through() -> None:
    seen: list[str] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append(str(scope["type"]))

    mw = RequestIdMiddleware(inner, SequenceIds())
    await mw({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    assert seen == ["lifespan"]


async def test_downstream_exception_is_logged_as_500_and_reraised(test_settings: Settings) -> None:
    stream = io.StringIO()
    configure_logging(test_settings, stream=stream)

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        raise RuntimeError("kaboom")

    mw = RequestIdMiddleware(inner, SequenceIds())
    scope = {"type": "http", "headers": [], "method": "GET", "path": "/x"}
    with pytest.raises(RuntimeError):
        await mw(scope, None, None)  # type: ignore[arg-type]
    line = json.loads(stream.getvalue().splitlines()[-1])
    assert line["event"] == "http_request"
    assert line["status_code"] == 500
    assert line["request_id"] == "req_test_1"


async def test_request_id_contextvar_reset_after_request(make_app: MakeApp, client_for: ClientFor) -> None:
    await client_for(make_app(_ok())).get("/healthz", headers={"X-Request-Id": "abc"})
    assert request_id.get() is None


def _limit_app() -> RequestIdMiddleware:
    inner = FastAPI()

    @inner.post("/echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"n": len(await request.body())}

    # Added the way create_app does it: inside the app's own middleware stack.
    inner.add_middleware(BodySizeLimitMiddleware, max_bytes=100)
    return RequestIdMiddleware(inner, SequenceIds())


def _limit_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=_limit_app()), base_url="http://test")


async def test_body_limit_rejects_declared_content_length() -> None:
    async with _limit_client() as client:
        r = await client.post("/echo", content=b"x" * 101)
    assert r.status_code == 413
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert body["code"] == "file_too_large"
    assert body["request_id"] == "req_test_1" == r.headers["x-request-id"]


async def test_body_limit_rejects_chunked_body_without_content_length() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"x" * 60
        yield b"x" * 41

    async with _limit_client() as client:
        r = await client.post("/echo", content=chunks())
    assert r.status_code == 413
    assert r.json()["code"] == "file_too_large"


async def test_body_limit_allows_body_at_limit() -> None:
    async with _limit_client() as client:
        r = await client.post("/echo", content=b"x" * 100)
    assert r.status_code == 200
    assert r.json() == {"n": 100}


async def test_body_limit_unparseable_content_length_passes_through() -> None:
    seen: list[str] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append("called")

    mw = BodySizeLimitMiddleware(inner, max_bytes=10)
    scope = {"type": "http", "headers": [(b"content-length", b"abc")], "method": "POST", "path": "/"}
    await mw(scope, None, None)  # type: ignore[arg-type]
    assert seen == ["called"]


async def test_body_limit_lifespan_scope_passes_through() -> None:
    seen: list[str] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append(str(scope["type"]))

    await BodySizeLimitMiddleware(inner)({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    assert seen == ["lifespan"]


async def test_body_limit_reraises_when_response_already_started() -> None:
    async def inner(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await receive()

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"x" * 11, "more_body": False}

    async def send(message: Any) -> None:
        return None

    mw = BodySizeLimitMiddleware(inner, max_bytes=10)
    scope = {"type": "http", "headers": [], "method": "POST", "path": "/"}
    with pytest.raises(_BodyTooLarge):
        await mw(scope, receive, send)
