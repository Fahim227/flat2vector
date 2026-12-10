from datetime import UTC, datetime, timedelta

import pytest

from app.container import UploadSourceResolver
from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.features.vector_jobs.domain import SourceImage
from app.shared.errors import NotFound
from tests.fakes import FakeClock, UploadStore, fake_uow_factory

NOW = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)
UPLOAD_ID = "upl_" + "1".zfill(22)


def _env() -> tuple[UploadSourceResolver, FakeClock]:
    store = UploadStore()
    store.uploads[UPLOAD_ID] = Upload.new(
        id=UPLOAD_ID,
        filename="a.jpg",
        content_type="image/jpeg",
        size_bytes=1,
        width=400,
        height=300,
        declared_kind=DeclaredKind.FLAT_SKETCH,
        kind=ImageKind.FLAT_SKETCH,
        confidence=0.9,
        sha256="a" * 64,
        client_ip_hash="h",
        now=NOW,
        ttl=timedelta(hours=24),
    )
    clock = FakeClock(NOW)
    return UploadSourceResolver(fake_uow_factory(store), clock), clock


async def test_ok() -> None:
    resolver, _ = _env()
    assert await resolver.resolve(UPLOAD_ID) == SourceImage(UPLOAD_ID, f"uploads/{UPLOAD_ID}/original.jpg")


@pytest.mark.parametrize("upload_id", ["bad", "upl_" + "9".zfill(22)])
async def test_malformed_and_unknown(upload_id: str) -> None:
    resolver, _ = _env()
    with pytest.raises(NotFound):
        await resolver.resolve(upload_id)


async def test_expired() -> None:
    resolver, clock = _env()
    clock.set(NOW + timedelta(hours=24))
    with pytest.raises(NotFound):
        await resolver.resolve(UPLOAD_ID)
