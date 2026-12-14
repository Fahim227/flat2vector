from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.main import create_app
from app.shared.config import Settings
from app.shared.http.security_headers import SECURITY_HEADERS

ClientFor = Callable[..., httpx.AsyncClient]
EXPECTED = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'none'",
}


def _app(test_settings: Settings, **update: Any) -> FastAPI:
    return create_app(test_settings.model_copy(update=update))


def test_header_values() -> None:
    assert {k.lower(): v for k, v in SECURITY_HEADERS.items()} == EXPECTED


@pytest.mark.parametrize("path", ["/healthz", "/v1/config", "/does-not-exist", "/v1/uploads/upl_nope"])
async def test_headers_on_ok_and_error_responses(
    test_settings: Settings, client_for: ClientFor, path: str
) -> None:
    r = await client_for(_app(test_settings), raise_app_exceptions=False).get(path)
    for name, value in EXPECTED.items():
        assert r.headers[name] == value, (path, r.status_code)


async def test_headers_on_a_405_and_on_a_cors_preflight(
    test_settings: Settings, client_for: ClientFor
) -> None:
    client = client_for(_app(test_settings))
    wrong_method = await client.delete("/healthz")
    assert wrong_method.status_code == 405
    preflight = await client.options(
        "/v1/uploads",
        headers={"Origin": "http://allowed.test", "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://allowed.test"
    for r in (wrong_method, preflight):
        for name, value in EXPECTED.items():
            assert r.headers[name] == value


async def test_an_existing_header_is_not_overwritten(test_settings: Settings, client_for: ClientFor) -> None:
    app = _app(test_settings)

    @app.get("/custom")
    async def custom() -> Any:
        from fastapi.responses import JSONResponse

        return JSONResponse({}, headers={"Referrer-Policy": "same-origin"})

    r = await client_for(app).get("/custom")
    assert r.headers["referrer-policy"] == "same-origin"
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_redirect_and_event_stream_responses_keep_their_own_headers(
    test_settings: Settings, client_for: ClientFor
) -> None:
    from fastapi.responses import RedirectResponse, StreamingResponse

    app = _app(test_settings)

    async def events() -> Any:
        yield b"event: progress\ndata: {}\n\n"

    @app.get("/redirect")
    async def redirect() -> RedirectResponse:
        return RedirectResponse("https://storage.example/file?sig=1", status_code=302)

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    client = client_for(app)
    redirected = await client.get("/redirect")
    assert redirected.status_code == 302
    assert redirected.headers["location"] == "https://storage.example/file?sig=1"
    streamed = await client.get("/stream")
    assert streamed.headers["content-type"].startswith("text/event-stream")
    assert streamed.headers["cache-control"] == "no-cache"
    assert streamed.text == "event: progress\ndata: {}\n\n"
    for r in (redirected, streamed):
        for name, value in EXPECTED.items():
            assert r.headers[name] == value


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_docs_and_schema_are_off_in_production(
    test_settings: Settings, client_for: ClientFor, path: str
) -> None:
    app = _app(test_settings, env="production")
    assert (await client_for(app).get(path)).status_code == 404
    assert app.openapi_url is None


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_docs_and_schema_stay_on_in_dev(
    test_settings: Settings, client_for: ClientFor, path: str
) -> None:
    r = await client_for(_app(test_settings)).get(path)
    assert r.status_code == 200
    if path != "/openapi.json":  # Swagger UI and ReDoc load scripts: no CSP on those two pages
        assert "content-security-policy" not in r.headers
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_metrics_is_not_part_of_the_public_app(test_settings: Settings, client_for: ClientFor) -> None:
    client = client_for(_app(test_settings))
    assert (await client.get("/metrics")).status_code == 404
    schema = (await client.get("/openapi.json")).json()
    assert "/metrics" not in schema["paths"]


def test_request_metrics_use_a_per_app_registry(test_settings: Settings) -> None:
    """Many apps in one test run must not clash on the global registry (production records to files)."""
    from prometheus_client import REGISTRY

    for _ in range(2):
        app = _app(test_settings)
        middleware = next(
            m for m in app.user_middleware if m.cls.__name__ == "PrometheusInstrumentatorMiddleware"
        )
        assert middleware.kwargs["registry"] is not REGISTRY
