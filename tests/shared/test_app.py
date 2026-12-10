from collections.abc import Callable

import httpx
from fastapi import FastAPI

from tests.fakes import FakeCheck

MakeApp = Callable[..., FastAPI]
ClientFor = Callable[..., httpx.AsyncClient]


async def test_preflight_from_allowed_origin(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([FakeCheck("database")])).options(
        "/healthz",
        headers={"Origin": "http://allowed.test", "Access-Control-Request-Method": "GET"},
    )
    assert r.headers["access-control-allow-origin"] == "http://allowed.test"
    assert "x-request-id" in r.headers


async def test_get_exposes_request_id_header(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([FakeCheck("database")])).get(
        "/healthz", headers={"Origin": "http://allowed.test"}
    )
    assert "X-Request-Id" in r.headers["access-control-expose-headers"]


async def test_disallowed_origin_gets_no_allow_origin(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app([FakeCheck("database")])).get(
        "/healthz", headers={"Origin": "http://evil.test"}
    )
    assert "access-control-allow-origin" not in r.headers
