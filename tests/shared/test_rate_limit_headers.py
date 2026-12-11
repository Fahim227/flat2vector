import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI

from app.shared.http.problem import register_exception_handlers
from app.shared.http.rate_limit import RateLimitHeadersMiddleware, RecordingRateLimiter
from app.shared.limits.policy import Bucket, enforce
from app.shared.ports import RateLimitDecision, RateLimiter
from tests.fakes import FakeRateLimiter

ClientFor = Callable[..., httpx.AsyncClient]


def _app(limiter: RateLimiter) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RateLimitHeadersMiddleware)
    register_exception_handlers(app)
    recording = RecordingRateLimiter(limiter)

    @app.get("/limited")
    async def limited() -> dict[str, bool]:
        await enforce(recording, Bucket.READS, "ip")
        return {"ok": True}

    @app.get("/free")
    async def free() -> dict[str, bool]:
        return {"ok": True}

    def sync_dep() -> None:
        # a sync dependency runs in the threadpool, in a copy of the context
        asyncio.run(enforce(recording, Bucket.READS, "ip-sync"))

    @app.get("/threaded", dependencies=[Depends(sync_dep)])
    async def threaded() -> dict[str, bool]:
        return {"ok": True}

    return app


async def test_headers_count_down_then_429(client_for: ClientFor) -> None:
    client = client_for(_app(FakeRateLimiter(limit=2)))
    r1 = await client.get("/limited")
    assert (r1.status_code, r1.headers["ratelimit-limit"], r1.headers["ratelimit-remaining"]) == (
        200,
        "2",
        "1",
    )
    r2 = await client.get("/limited")
    assert r2.headers["ratelimit-remaining"] == "0"
    r3 = await client.get("/limited")
    assert r3.status_code == 429
    assert r3.headers["content-type"].startswith("application/problem+json")
    assert r3.headers["retry-after"] == "60"
    assert r3.headers["ratelimit-remaining"] == "0"
    assert r3.headers["ratelimit-limit"] == "2"


async def test_route_without_a_hit_has_no_headers(client_for: ClientFor) -> None:
    r = await client_for(
        _app(FakeRateLimiter()),
    ).get("/free")
    assert "ratelimit-limit" not in r.headers
    assert "ratelimit-remaining" not in r.headers


class DegradedLimiter:
    async def hit(self, bucket: str, key: str) -> RateLimitDecision:
        return RateLimitDecision(
            allowed=True,
            limit=5,
            remaining=5,
            reset_at=datetime(2026, 12, 11, tzinfo=UTC),
            retry_after_s=0,
            degraded=True,
        )


async def test_degraded_decision_sends_no_headers(client_for: ClientFor) -> None:
    r = await client_for(_app(DegradedLimiter())).get("/limited")
    assert r.status_code == 200
    assert "ratelimit-limit" not in r.headers


async def test_concurrent_requests_each_see_their_own_remaining(client_for: ClientFor) -> None:
    client = client_for(_app(FakeRateLimiter(limit=100)))
    responses = await asyncio.gather(*(client.get("/limited") for _ in range(20)))
    remaining = sorted(int(r.headers["ratelimit-remaining"]) for r in responses)
    assert remaining == list(range(80, 100))  # a distinct value per request: no cross-talk


async def test_sync_dependency_in_the_threadpool_still_records(client_for: ClientFor) -> None:
    r = await client_for(_app(FakeRateLimiter(limit=7))).get("/threaded")
    assert r.status_code == 200
    assert r.headers["ratelimit-limit"] == "7"
    assert r.headers["ratelimit-remaining"] == "6"


_ = Annotated  # keep the import used if the dependency style changes
