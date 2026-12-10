from collections.abc import Callable

import httpx
from fastapi import FastAPI

from app.features.meta.ports import HealthCheck
from tests.fakes import FakeCheck

MakeApp = Callable[..., FastAPI]
ClientFor = Callable[..., httpx.AsyncClient]

NAMES = ("database", "redis", "storage", "worker")


def _checks(**healthy: bool) -> list[HealthCheck]:
    return [FakeCheck(n, healthy=healthy.get(n, True)) for n in NAMES]


async def test_healthz_returns_ok(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_checks())).get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_readyz_all_up_returns_200(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_checks())).get("/readyz")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    assert r.json() == {
        "status": "ok",
        "checks": {"database": "up", "redis": "up", "storage": "up", "worker": "up"},
    }


async def test_readyz_database_down_returns_503_problem(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_checks(database=False))).get("/readyz")
    assert r.status_code == 503
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert body["code"] == "service_unavailable"
    assert body["checks"] == {"database": "down", "redis": "up", "storage": "up", "worker": "up"}
    assert "database" in body["detail"]


async def test_readyz_worker_down_only(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_checks(worker=False))).get("/readyz")
    assert r.status_code == 503
    assert r.json()["detail"] == "Unavailable dependencies: worker"


async def test_readyz_storage_down(make_app: MakeApp, client_for: ClientFor) -> None:
    r = await client_for(make_app(_checks(storage=False))).get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["storage"] == "down"
