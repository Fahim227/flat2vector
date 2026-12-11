from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.container import get_upload_service
from app.features.uploads.domain import ImageKind
from app.features.uploads.service import UploadService
from app.features.uploads.validation import default_validators
from app.main import create_app
from app.shared.config import Settings
from app.shared.http.client_ip import hash_ip
from app.shared.http.middleware import MAX_REQUEST_BYTES
from app.shared.http.rate_limit import RecordingRateLimiter
from tests.conftest import TEST_IP_SECRET
from tests.fakes import (
    FakeClassifier,
    FakeClock,
    FakeIds,
    FakeRateLimiter,
    InMemoryStorage,
    UploadStore,
    fake_uow_factory,
    override_limits,
)
from tests.features.uploads.images import make_image, padded_png

ClientFor = Callable[..., httpx.AsyncClient]

JPEG = make_image("JPEG", size=(400, 300))
OUT_KEYS = {
    "id",
    "filename",
    "content_type",
    "size_bytes",
    "width",
    "height",
    "declared_kind",
    "detected_kind",
    "kind_confidence",
    "suggested_flow",
    "preview_url",
    "expires_at",
}


class Env:
    def __init__(
        self, test_settings: Settings, classifier: FakeClassifier | None = None, limit: int = 1000
    ) -> None:
        self.limiter = FakeRateLimiter(limit=limit)
        self.store = UploadStore()
        self.storage = InMemoryStorage()
        self.classifier = classifier or FakeClassifier(ImageKind.FLAT_SKETCH, 0.94)
        self.service = UploadService(
            uow=fake_uow_factory(self.store),
            storage=self.storage,
            signer=self.storage,
            classifier=self.classifier,
            validators=default_validators(),
            ids=FakeIds(),
            clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
            ttl=timedelta(hours=24),
            limiter=RecordingRateLimiter(self.limiter),
        )
        self.app: FastAPI = create_app(test_settings)
        override_limits(self.app, self.limiter)
        self.app.dependency_overrides[get_upload_service] = lambda: self.service


@pytest.fixture
def make_env(test_settings: Settings) -> Callable[..., Env]:
    return lambda classifier=None, limit=1000: Env(test_settings, classifier, limit)


def _files(data: bytes, name: str = "jacket.jpg") -> dict[str, Any]:
    return {"file": (name, data, "application/octet-stream")}


async def test_post_flat_sketch_returns_201_with_full_body(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env()
    r = await client_for(env.app).post(
        "/v1/uploads", files=_files(JPEG), data={"declared_kind": "flat_sketch"}
    )
    assert r.status_code == 201
    body = r.json()
    assert set(body) == OUT_KEYS
    assert body["declared_kind"] == "flat_sketch"
    assert body["detected_kind"] == "flat_sketch"
    assert body["kind_confidence"] == 0.94
    assert body["suggested_flow"] == "vector"
    assert body["content_type"] == "image/jpeg"
    assert (body["width"], body["height"]) == (400, 300)
    assert body["expires_at"].endswith("Z")
    assert body["preview_url"].startswith("https://signed.test/uploads/")
    assert r.headers["x-request-id"]


async def test_post_photo_suggests_sketch(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"}
    )
    assert r.status_code == 201
    assert r.json()["suggested_flow"] == "sketch"


async def test_declared_flat_with_classifier_photo_has_no_override(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(FakeClassifier(ImageKind.PHOTO, 0.95))
    r = await client_for(env.app).post(
        "/v1/uploads", files=_files(JPEG), data={"declared_kind": "flat_sketch"}
    )
    assert r.status_code == 201
    body = r.json()
    assert body["suggested_flow"] == "vector"
    assert body["detected_kind"] == "photo"
    assert set(body) == OUT_KEYS


async def test_missing_declared_kind_is_422(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    env = make_env()
    r = await client_for(env.app).post("/v1/uploads", files=_files(JPEG))
    assert r.status_code == 422
    assert r.headers["content-type"] == "application/problem+json"
    body = r.json()
    assert body["code"] == "validation_error"
    assert any("declared_kind" in e["loc"] for e in body["errors"])
    assert env.classifier.calls == []
    assert env.storage.objects == {}


@pytest.mark.parametrize("value", ["sketch", "Photo", ""])
async def test_invalid_declared_kind_is_422(
    make_env: Callable[..., Env], client_for: ClientFor, value: str
) -> None:
    env = make_env()
    r = await client_for(env.app).post("/v1/uploads", files=_files(JPEG), data={"declared_kind": value})
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"
    assert env.classifier.calls == []
    assert env.storage.objects == {}
    assert env.store.opened == 0


async def test_post_png(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    png = make_image("PNG", size=(300, 300))
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(png, "x.jpg"), data={"declared_kind": "photo"}
    )
    assert r.status_code == 201
    assert r.json()["content_type"] == "image/png"
    assert r.json()["filename"] == "x.jpg"


async def test_too_small_image_is_400(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    small = make_image("PNG", size=(100, 100))
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(small), data={"declared_kind": "photo"}
    )
    assert r.status_code == 400
    assert r.json()["code"] == "invalid_image"
    assert r.headers["content-type"] == "application/problem+json"


async def test_over_20_mib_is_413(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    data = b"\xff\xd8\xff" + b"\x00" * (20 * 1024 * 1024 - 2)
    assert len(data) == 20 * 1024 * 1024 + 1
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(data), data={"declared_kind": "photo"}
    )
    assert r.status_code == 413
    assert r.json()["code"] == "file_too_large"


async def test_exactly_20_mib_is_201(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    data = padded_png(20 * 1024 * 1024)
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(data), data={"declared_kind": "photo"}
    )
    assert r.status_code == 201
    assert r.json()["size_bytes"] == 20 * 1024 * 1024


async def test_body_over_21_mib_is_413_from_middleware(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env()
    r = await client_for(env.app).post(
        "/v1/uploads", files=_files(b"x" * (MAX_REQUEST_BYTES + 1)), data={"declared_kind": "photo"}
    )
    assert r.status_code == 413
    assert r.json()["code"] == "file_too_large"
    assert env.classifier.calls == []


async def test_chunked_body_over_21_mib_is_413(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    async def body() -> AsyncIterator[bytes]:
        yield (
            b'--abc\r\nContent-Disposition: form-data; name="declared_kind"\r\n\r\nphoto\r\n'
            b'--abc\r\nContent-Disposition: form-data; name="file"; filename="a.jpg"\r\n\r\n'
        )
        for _ in range(22):
            yield b"x" * (1024 * 1024)

    r = await client_for(make_env().app).post(
        "/v1/uploads", content=body(), headers={"content-type": "multipart/form-data; boundary=abc"}
    )
    assert r.status_code == 413
    assert r.json()["code"] == "file_too_large"


async def test_text_is_415(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(b"hello", "notes.txt"), data={"declared_kind": "flat_sketch"}
    )
    assert r.status_code == 415
    assert r.json()["code"] == "unsupported_media_type"


async def test_empty_file_is_400(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    r = await client_for(make_env().app).post(
        "/v1/uploads", files=_files(b""), data={"declared_kind": "flat_sketch"}
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "The file is empty."


async def test_missing_file_field_is_422(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    r = await client_for(make_env().app).post("/v1/uploads", data={"declared_kind": "photo"})
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"


@pytest.mark.parametrize("upload_id", ["upl_doesnotexist0000000000", "abc", "upl_" + "a" * 300])
async def test_get_unknown_is_404(
    make_env: Callable[..., Env], client_for: ClientFor, upload_id: str
) -> None:
    r = await client_for(make_env().app).get(f"/v1/uploads/{upload_id}")
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


async def test_post_then_get(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    client = client_for(make_env().app)
    created = (await client.post("/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"})).json()
    r = await client.get(f"/v1/uploads/{created['id']}")
    assert r.status_code == 200
    fetched = r.json()
    assert fetched["preview_url"]
    assert fetched["declared_kind"] == "photo"
    assert fetched["suggested_flow"] == "sketch"
    assert {k: v for k, v in fetched.items() if k != "preview_url"} == {
        k: v for k, v in created.items() if k != "preview_url"
    }


async def test_same_client_gets_same_ip_hash(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    env = make_env()
    client = client_for(env.app)
    for _ in range(2):
        r = await client.post("/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"})
        assert r.status_code == 201
    hashes = {u.client_ip_hash for u in env.store.uploads.values()}
    assert len(env.store.uploads) == 2
    assert len(hashes) == 1
    (h,) = hashes
    assert h != "127.0.0.1"
    assert len(h) == 64
    assert h == hash_ip("127.0.0.1", TEST_IP_SECRET)


async def test_post_carries_rate_limit_headers(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    r = await client_for(make_env(limit=30).app).post(
        "/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"}
    )
    assert r.status_code == 201
    assert r.headers["ratelimit-limit"] == "30"
    assert r.headers["ratelimit-remaining"] == "29"


async def test_post_429_when_denied_and_nothing_stored(
    make_env: Callable[..., Env], client_for: ClientFor
) -> None:
    env = make_env(limit=1)
    client = client_for(env.app)
    assert (
        await client.post("/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"})
    ).status_code == 201
    stored = dict(env.storage.objects)
    r = await client.post("/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"})
    assert r.status_code == 429
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.headers["retry-after"] == "60"
    assert r.headers["ratelimit-remaining"] == "0"
    body = r.json()
    assert body["code"] == "rate_limited"
    assert body["title"] == "Too many uploads"
    assert body["detail"] == "You can upload 1 images an hour. Try again in 1 min."
    assert env.storage.objects == stored
    assert len(env.store.uploads) == 1


async def test_get_upload_is_read_limited(make_env: Callable[..., Env], client_for: ClientFor) -> None:
    env = make_env(limit=1)
    client = client_for(env.app)
    created = (await client.post("/v1/uploads", files=_files(JPEG), data={"declared_kind": "photo"})).json()
    first = await client.get(f"/v1/uploads/{created['id']}")
    assert first.status_code == 200
    assert first.headers["ratelimit-limit"] == "1"
    r = await client.get(f"/v1/uploads/{created['id']}")
    assert r.status_code == 429
    assert r.json()["detail"] == "You can make 1 requests a minute. Try again in 1 min."
