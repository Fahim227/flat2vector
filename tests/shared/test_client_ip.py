from types import SimpleNamespace
from typing import Any, cast

from pydantic import SecretStr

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
