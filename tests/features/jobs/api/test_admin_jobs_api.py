from datetime import timedelta

import pytest
from pydantic import SecretStr

from app.features.jobs.domain import JobType
from app.features.jobs.state_machine import JobStatus
from app.shared.config import Settings
from tests.features.jobs.api.test_jobs_list_api import CID, NOW, OTHER_CID, ClientFor, Env, _id

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}
URL = "/v1/admin/jobs"


@pytest.fixture
def admin_settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(update={"admin_api_key": SecretStr(KEY)})


@pytest.fixture
def env(admin_settings: Settings) -> Env:
    return Env(admin_settings)


async def test_unset_key_is_404_even_with_a_header(test_settings: Settings, client_for: ClientFor) -> None:
    e = Env(test_settings)
    r = await client_for(e.app).get(URL, headers=AUTH)
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
    assert e.limiter.hits == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Bearer {KEY}x"},
        {"Authorization": KEY},
        {"Authorization": f"Basic {KEY}"},
        {"Authorization": "Bearer "},
    ],
)
async def test_missing_or_wrong_key_is_401(env: Env, client_for: ClientFor, headers: dict[str, str]) -> None:
    env.add(1)
    r = await client_for(env.app).get(URL, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["code"] == "unauthorized"
    assert body["status"] == 401
    assert KEY not in r.text


async def test_lists_every_owner_and_unowned_jobs(env: Env, client_for: ClientFor) -> None:
    env.add(1)
    env.add(2, cid=OTHER_CID, at=NOW + timedelta(seconds=1))
    env.add(3, cid=None, at=NOW + timedelta(seconds=2))
    env.add(4, at=NOW - timedelta(hours=25))  # expired
    r = await client_for(env.app).get(URL, headers=AUTH)
    assert r.status_code == 200
    assert [i["id"] for i in r.json()["items"]] == [_id(3), _id(2), _id(1)]
    assert "ratelimit-limit" in r.headers
    assert [bucket for bucket, _ in env.limiter.hits] == ["reads"]


async def test_client_id_header_is_ignored(env: Env, client_for: ClientFor) -> None:
    env.add(1, cid=OTHER_CID)
    r = await client_for(env.app).get(URL, headers={**AUTH, "X-Client-Id": CID})
    assert [i["id"] for i in r.json()["items"]] == [_id(1)]


async def test_filters(env: Env, client_for: ClientFor) -> None:
    env.add(1, status=JobStatus.RUNNING, cid=None)
    env.add(2, status=JobStatus.QUEUED, cid=OTHER_CID, at=NOW + timedelta(seconds=1))
    env.add(3, status=JobStatus.SUCCEEDED, type=JobType.SKETCH, at=NOW + timedelta(seconds=2))
    c = client_for(env.app)
    active = await c.get(URL, params=[("status", "queued"), ("status", "running")], headers=AUTH)
    assert [i["id"] for i in active.json()["items"]] == [_id(2), _id(1)]
    sketch = await c.get(URL, params={"type": "sketch"}, headers=AUTH)
    assert [i["id"] for i in sketch.json()["items"]] == [_id(3)]
    window = await c.get(
        URL,
        params={"created_after": (NOW + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")},
        headers=AUTH,
    )
    assert [i["id"] for i in window.json()["items"]] == [_id(3), _id(2)]


async def test_cursor_walk_across_owners(env: Env, client_for: ClientFor) -> None:
    for n in range(1, 6):
        env.add(n, cid=(CID, OTHER_CID, None)[n % 3], at=NOW + timedelta(seconds=n))
    c = client_for(env.app)
    seen: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        body = (await c.get(URL, params=params, headers=AUTH)).json()
        seen += [i["id"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == [_id(n) for n in range(5, 0, -1)]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "type=nope", "status=nope"])
async def test_bad_query_is_422_after_auth(env: Env, client_for: ClientFor, query: str) -> None:
    r = await client_for(env.app).get(f"{URL}?{query}", headers=AUTH)
    assert r.status_code == 422


async def test_bad_cursor_is_400(env: Env, client_for: ClientFor) -> None:
    r = await client_for(env.app).get(f"{URL}?cursor=!!!", headers=AUTH)
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_cursor"


async def test_429_when_the_limit_is_exhausted(admin_settings: Settings, client_for: ClientFor) -> None:
    e = Env(admin_settings, limit=1)
    c = client_for(e.app)
    await c.get(URL, headers={"Authorization": "Bearer wrong"})  # failed guesses count too
    r = await c.get(URL, headers=AUTH)
    assert r.status_code == 429
