import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.features.uploads.domain import (
    DeclaredKind,
    FileTooLarge,
    ImageKind,
    InvalidImage,
    SuggestedFlow,
    UnsupportedMediaType,
)
from app.features.uploads.service import UploadService
from app.features.uploads.validation import default_validators
from app.shared.errors import NotFound, RateLimited
from tests.fakes import (
    FakeClassifier,
    FakeClock,
    FakeIds,
    FakeRateLimiter,
    InMemoryStorage,
    UploadStore,
    fake_uow_factory,
)
from tests.features.uploads.images import make_image

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
TTL = timedelta(hours=24)
IP = "h" * 64
JPEG = make_image("JPEG", size=(400, 300))
PNG = make_image("PNG", size=(400, 300))


class Env:
    def __init__(
        self, classifier: FakeClassifier | None = None, ttl: timedelta = TTL, limit: int = 1000
    ) -> None:
        self.limiter = FakeRateLimiter(limit=limit)
        self.store = UploadStore()
        self.storage = InMemoryStorage()
        self.classifier = classifier or FakeClassifier()
        self.clock = FakeClock(NOW)
        self.svc = UploadService(
            uow=fake_uow_factory(self.store),
            storage=self.storage,
            signer=self.storage,
            classifier=self.classifier,
            validators=default_validators(),
            ids=FakeIds(),
            clock=self.clock,
            ttl=ttl,
            limiter=self.limiter,
        )


async def test_happy_path_flat_sketch() -> None:
    env = Env()
    view = await env.svc.create(JPEG, "jacket.jpg", DeclaredKind.FLAT_SKETCH, IP)
    u = view.upload
    assert u.id == "upl_" + "1".zfill(22)
    assert set(env.storage.objects) == {f"uploads/{u.id}/original.jpg", f"uploads/{u.id}/preview.webp"}
    assert env.storage.objects[f"uploads/{u.id}/original.jpg"][1] == "image/jpeg"
    assert env.storage.objects[f"uploads/{u.id}/preview.webp"][1] == "image/webp"
    assert env.store.uploads == {u.id: u}
    assert env.store.committed == 1
    assert view.preview_url == f"https://signed.test/uploads/{u.id}/preview.webp?ttl=900"
    assert u.expires_at == NOW + TTL
    assert u.sha256 == hashlib.sha256(JPEG).hexdigest()
    assert u.size_bytes == len(JPEG)
    assert u.declared_kind is DeclaredKind.FLAT_SKETCH
    assert u.client_ip_hash == IP
    assert u.filename == "jacket.jpg"
    stored_clean = env.storage.objects[u.storage_key][0]
    assert env.classifier.calls == [stored_clean]
    assert env.classifier.calls[0] != JPEG


@pytest.mark.parametrize(
    ("declared", "flow"),
    [(DeclaredKind.FLAT_SKETCH, SuggestedFlow.VECTOR), (DeclaredKind.PHOTO, SuggestedFlow.SKETCH)],
)
async def test_suggested_flow_follows_declared_kind(declared: DeclaredKind, flow: SuggestedFlow) -> None:
    view = await Env().svc.create(JPEG, "a.jpg", declared, IP)
    assert view.upload.suggested_flow is flow


async def test_flat_declared_but_classifier_says_photo() -> None:
    env = Env(FakeClassifier(ImageKind.PHOTO, 0.95))
    u = (await env.svc.create(JPEG, "a.jpg", DeclaredKind.FLAT_SKETCH, IP)).upload
    assert u.suggested_flow is SuggestedFlow.VECTOR
    assert u.detected_kind is ImageKind.PHOTO


async def test_photo_declared_but_classifier_says_flat() -> None:
    env = Env(FakeClassifier(ImageKind.FLAT_SKETCH, 0.95))
    u = (await env.svc.create(JPEG, "a.jpg", DeclaredKind.PHOTO, IP)).upload
    assert u.suggested_flow is SuggestedFlow.SKETCH
    assert u.detected_kind is ImageKind.FLAT_SKETCH


async def test_low_confidence_is_unknown_but_flow_follows_declared() -> None:
    env = Env(FakeClassifier(ImageKind.PHOTO, 0.5))
    u = (await env.svc.create(JPEG, "a.jpg", DeclaredKind.PHOTO, IP)).upload
    assert u.detected_kind is ImageKind.UNKNOWN
    assert u.kind_confidence == 0.5
    assert u.suggested_flow is SuggestedFlow.SKETCH


async def test_png_gets_png_key() -> None:
    env = Env()
    u = (await env.svc.create(PNG, "a.jpg", DeclaredKind.FLAT_SKETCH, IP)).upload
    assert u.content_type == "image/png"
    assert u.storage_key.endswith("/original.png")
    assert u.filename == "a.jpg"


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"a" * (20 * 1024 * 1024 + 1), FileTooLarge),
        (b"plain text", UnsupportedMediaType),
        (b"", InvalidImage),
        (make_image("PNG", size=(100, 100)), InvalidImage),
    ],
)
async def test_failures_leave_nothing_behind(data: bytes, error: type[Exception]) -> None:
    env = Env()
    with pytest.raises(error):
        await env.svc.create(data, "a.png", DeclaredKind.PHOTO, IP)
    assert env.storage.objects == {}
    assert env.store.uploads == {}
    assert env.store.opened == 0
    assert env.classifier.calls == []


async def test_get_existing_returns_view_with_fresh_url() -> None:
    env = Env()
    created = await env.svc.create(JPEG, "a.jpg", DeclaredKind.PHOTO, IP)
    view = await env.svc.get(created.upload.id)
    assert view.upload == created.upload
    assert view.upload.declared_kind is DeclaredKind.PHOTO
    assert view.preview_url == created.preview_url


async def test_get_unknown_is_not_found() -> None:
    with pytest.raises(NotFound):
        await Env().svc.get("upl_doesnotexist0000000000")


@pytest.mark.parametrize("bad", ["abc", "upl_short", "upl_" + "a" * 300, ""])
async def test_get_malformed_id_does_not_open_uow(bad: str) -> None:
    env = Env()
    with pytest.raises(NotFound):
        await env.svc.get(bad)
    assert env.store.opened == 0


async def test_get_expired_is_not_found() -> None:
    env = Env()
    created = await env.svc.create(JPEG, "a.jpg", DeclaredKind.PHOTO, IP)
    env.clock.set(NOW + TTL)
    with pytest.raises(NotFound):
        await env.svc.get(created.upload.id)


async def test_zero_ttl_create_succeeds_and_get_is_not_found() -> None:
    env = Env(ttl=timedelta(0))
    created = await env.svc.create(JPEG, "a.jpg", DeclaredKind.PHOTO, IP)
    assert created.upload.expires_at == created.upload.created_at
    with pytest.raises(NotFound):
        await env.svc.get(created.upload.id)


async def test_uow_exit_without_commit_discards_adds() -> None:
    store = UploadStore()
    factory = fake_uow_factory(store)
    env = Env()
    created = await env.svc.create(JPEG, "a.jpg", DeclaredKind.PHOTO, IP)
    async with factory() as uow:
        await uow.uploads.add(replace(created.upload, id="upl_" + "z" * 22))
    assert store.uploads == {}
    assert store.committed == 0


async def test_limiter_is_hit_first_with_uploads_bucket() -> None:
    env = Env()
    await env.svc.create(JPEG, "a.jpg", DeclaredKind.FLAT_SKETCH, IP)
    assert env.limiter.hits == [("uploads", IP)]


async def test_denied_upload_stores_nothing_and_runs_no_validators() -> None:
    env = Env(limit=1)
    await env.svc.create(JPEG, "a.jpg", DeclaredKind.FLAT_SKETCH, IP)
    stored = dict(env.storage.objects)
    with pytest.raises(RateLimited) as exc:
        await env.svc.create(b"not an image", "b.jpg", DeclaredKind.FLAT_SKETCH, IP)
    assert exc.value.status == 429
    assert env.storage.objects == stored
    assert len(env.store.uploads) == 1
    assert len(env.classifier.calls) == 1  # only the first upload reached the classifier
