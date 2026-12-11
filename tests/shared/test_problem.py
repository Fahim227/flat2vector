import io
import json
from collections.abc import Callable

import httpx
from fastapi import FastAPI

from app.shared.config import Settings
from app.shared.errors import DomainError, NotFound, RateLimited, ServiceUnavailable
from app.shared.logging import configure_logging

MakeApp = Callable[..., FastAPI]
ClientFor = Callable[..., httpx.AsyncClient]


class BoomError(DomainError):
    code = "boom"
    title = "BoomError happened"


async def test_domain_error_maps_to_problem_json(make_app: MakeApp, client_for: ClientFor) -> None:
    app = make_app([])

    @app.get("/_boom")
    async def _boom() -> None:
        raise BoomError("it broke")

    r = await client_for(app).get("/_boom")
    assert r.status_code == 400
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert body["code"] == "boom"
    assert body["title"] == "BoomError happened"
    assert body["detail"] == "it broke"
    assert body["type"] == "https://flat2vector.app/errors/boom"
    assert body["status"] == 400
    assert body["request_id"] == r.headers["x-request-id"]


async def test_not_found_maps_to_404(make_app: MakeApp, client_for: ClientFor) -> None:
    app = make_app([])

    @app.get("/_missing")
    async def _missing() -> None:
        raise NotFound("gone")

    r = await client_for(app).get("/_missing")
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


async def test_unhandled_exception_is_500_problem(
    make_app: MakeApp, client_for: ClientFor, test_settings: Settings
) -> None:
    app = make_app([])

    @app.get("/_kaboom")
    async def _kaboom() -> None:
        raise RuntimeError("kaboom")

    stream = io.StringIO()
    configure_logging(test_settings, stream=stream)
    r = await client_for(app, raise_app_exceptions=False).get("/_kaboom", headers={"X-Request-Id": "rid-500"})
    assert r.status_code == 500
    assert r.headers["content-type"] == "application/problem+json"
    assert r.headers["x-request-id"] == "rid-500"
    body = r.json()
    assert body["code"] == "internal_error"
    assert body["request_id"] == "rid-500"
    assert "kaboom" not in r.text
    lines = [json.loads(ln) for ln in stream.getvalue().splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln["event"] == "unhandled_exception"]
    assert len(errors) == 1
    assert errors[0]["request_id"] == "rid-500"
    assert "kaboom" in errors[0]["exception"]


async def test_request_validation_error_maps_to_422_problem(make_app: MakeApp, client_for: ClientFor) -> None:
    app = make_app([])

    @app.get("/_needs_q")
    async def _needs_q(q: int) -> dict[str, int]:
        return {"q": q}

    r = await client_for(app).get("/_needs_q", params={"q": "not-a-number"})
    assert r.status_code == 422
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert body["code"] == "validation_error"
    assert body["request_id"] == r.headers["x-request-id"]
    assert body["errors"][0]["loc"] == ["query", "q"]
    assert "input" not in body["errors"][0]
    assert "not-a-number" not in r.text


class HeaderError(DomainError):
    code = "with_headers"
    title = "Default title"
    status = 418

    def problem_title(self) -> str:
        return "Overridden title"

    def headers(self) -> dict[str, str]:
        return {"X-Extra": "yes"}


async def test_domain_error_headers_and_title_override(make_app: MakeApp, client_for: ClientFor) -> None:
    app = make_app([])

    @app.get("/_headers")
    async def _headers() -> None:
        raise HeaderError("teapot")

    r = await client_for(app).get("/_headers")
    assert r.status_code == 418
    assert r.headers["x-extra"] == "yes"
    assert r.json()["title"] == "Overridden title"


async def test_rate_limited_and_service_unavailable_responses(
    make_app: MakeApp, client_for: ClientFor
) -> None:
    app = make_app([])

    @app.get("/_limited")
    async def _limited() -> None:
        raise RateLimited("slow down", retry_after_s=0)

    @app.get("/_down")
    async def _down() -> None:
        raise ServiceUnavailable("later")

    client = client_for(app)
    r = await client.get("/_limited")
    assert (r.status_code, r.headers["retry-after"]) == (429, "1")
    assert (r.json()["code"], r.json()["title"]) == ("rate_limited", "Too many requests")
    r = await client.get("/_down")
    assert (r.status_code, r.json()["code"], r.json()["title"]) == (
        503,
        "service_unavailable",
        "Service unavailable",
    )
    assert "retry-after" not in r.headers
