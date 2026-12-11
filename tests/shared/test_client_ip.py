from types import SimpleNamespace
from typing import Any, cast

import httpx
from fastapi import Depends, FastAPI, Request
from pydantic import SecretStr
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.shared.http.client_ip import client_ip_hash, hash_ip

SECRET = "a" * 32


def test_hash_ip_is_deterministic_hex() -> None:
    first = hash_ip("203.0.113.7", SECRET)
    assert first == hash_ip("203.0.113.7", SECRET)
    assert len(first) == 64
    int(first, 16)


def test_hash_ip_differs_by_secret_and_ip() -> None:
    base = hash_ip("203.0.113.7", SECRET)
    assert base != hash_ip("203.0.113.7", "b" * 32)
    assert base != hash_ip("203.0.113.8", SECRET)


def test_hash_does_not_contain_ip() -> None:
    assert "203.0.113.7" not in hash_ip("203.0.113.7", SECRET)


def _request(client: object) -> Any:
    settings = SimpleNamespace(ip_hash_secret=SecretStr(SECRET))
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    return cast(Any, SimpleNamespace(client=client, app=app))


def test_client_ip_hash_uses_client_host() -> None:
    request = _request(SimpleNamespace(host="203.0.113.7", port=1234))
    assert client_ip_hash(request) == hash_ip("203.0.113.7", SECRET)


def test_client_ip_hash_without_client_hashes_unknown() -> None:
    assert client_ip_hash(_request(None)) == hash_ip("unknown", SECRET)


def _echo_app(wrap_proxy: bool) -> Any:
    app = FastAPI()
    app.state.settings = SimpleNamespace(ip_hash_secret=SecretStr(SECRET))

    @app.get("/ip")
    async def ip(h: str = Depends(client_ip_hash)) -> dict[str, str]:
        return {"hash": h}

    @app.get("/raw")
    async def raw(request: Request) -> dict[str, str]:
        return {"host": request.client.host if request.client else ""}

    return ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1") if wrap_proxy else app


async def _hash_for(app: Any, peer: str, xff: str | None) -> str:
    transport = httpx.ASGITransport(app=app, client=(peer, 5000))
    headers = {"X-Forwarded-For": xff} if xff else {}
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return str((await c.get("/ip", headers=headers)).json()["hash"])


async def test_forwarded_for_is_ignored_without_the_proxy_middleware() -> None:
    got = await _hash_for(_echo_app(False), "10.0.0.5", "9.9.9.9")
    assert got == hash_ip("10.0.0.5", SECRET)


async def test_forwarded_for_from_an_untrusted_peer_is_ignored() -> None:
    got = await _hash_for(_echo_app(True), "10.0.0.5", "9.9.9.9")
    assert got == hash_ip("10.0.0.5", SECRET)


async def test_forwarded_for_from_a_trusted_peer_is_honoured_by_uvicorn_not_by_us() -> None:
    got = await _hash_for(_echo_app(True), "127.0.0.1", "9.9.9.9")
    assert got == hash_ip("9.9.9.9", SECRET)
