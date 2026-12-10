from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.features.uploads.domain import (
    UPLOAD_ID_RE,
    DeclaredKind,
    ImageKind,
    SuggestedFlow,
    Upload,
    decide_kind,
    sanitize_filename,
    suggested_flow,
)

NOW = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
TTL = timedelta(hours=24)


def _new(**overrides: Any) -> Upload:
    args: dict[str, Any] = {
        "id": "upl_" + "a" * 22,
        "filename": "jacket.jpg",
        "content_type": "image/jpeg",
        "size_bytes": 1000,
        "width": 400,
        "height": 300,
        "declared_kind": DeclaredKind.FLAT_SKETCH,
        "kind": ImageKind.FLAT_SKETCH,
        "confidence": 0.94,
        "sha256": "0" * 64,
        "client_ip_hash": "h" * 64,
        "now": NOW,
        "ttl": TTL,
    }
    args.update(overrides)
    return Upload.new(**args)


def test_new_jpeg_keys_and_times() -> None:
    u = _new()
    assert u.storage_key == f"uploads/{u.id}/original.jpg"
    assert u.preview_key == f"uploads/{u.id}/preview.webp"
    assert u.created_at == NOW.replace(microsecond=0)
    assert u.created_at.microsecond == 0
    assert u.expires_at == u.created_at + TTL
    assert u.declared_kind is DeclaredKind.FLAT_SKETCH
    assert u.kind_confidence == 0.94


def test_new_png_key() -> None:
    assert _new(content_type="image/png", filename="a.png").storage_key.endswith("/original.png")


def test_new_sanitizes_filename() -> None:
    assert _new(filename="../../x.jpg").filename == "x.jpg"
    assert _new(filename=None).filename == "upload.jpg"


def test_new_rejects_naive_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _new(now=datetime(2026, 1, 1))


def test_new_rejects_bad_confidence() -> None:
    with pytest.raises(ValueError, match="confidence"):
        _new(confidence=1.1)
    with pytest.raises(ValueError, match="confidence"):
        _new(confidence=-0.1)


def test_new_rejects_unsupported_content_type() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        _new(content_type="image/gif")


def test_suggested_flow_function() -> None:
    assert suggested_flow(DeclaredKind.FLAT_SKETCH) is SuggestedFlow.VECTOR
    assert suggested_flow(DeclaredKind.PHOTO) is SuggestedFlow.SKETCH


@pytest.mark.parametrize("declared", list(DeclaredKind))
@pytest.mark.parametrize(
    ("kind", "confidence"),
    [(ImageKind.PHOTO, 0.95), (ImageKind.FLAT_SKETCH, 0.95), (ImageKind.FLAT_SKETCH, 0.5)],
)
def test_upload_suggested_flow_follows_declared_kind_only(
    declared: DeclaredKind, kind: ImageKind, confidence: float
) -> None:
    u = _new(declared_kind=declared, kind=kind, confidence=confidence)
    assert u.suggested_flow is suggested_flow(declared)


@pytest.mark.parametrize(
    ("kind", "confidence", "expected"),
    [
        (ImageKind.FLAT_SKETCH, 0.94, ImageKind.FLAT_SKETCH),
        (ImageKind.PHOTO, 0.55, ImageKind.PHOTO),
        (ImageKind.PHOTO, 0.5499, ImageKind.UNKNOWN),
    ],
)
def test_decide_kind(kind: ImageKind, confidence: float, expected: ImageKind) -> None:
    assert decide_kind(kind, confidence) is expected


def test_low_confidence_sets_detected_unknown_but_keeps_confidence() -> None:
    u = _new(kind=ImageKind.PHOTO, confidence=0.5)
    assert u.detected_kind is ImageKind.UNKNOWN
    assert u.kind_confidence == 0.5


def test_is_expired_boundaries() -> None:
    u = _new()
    assert not u.is_expired(u.expires_at - timedelta(microseconds=1))
    assert u.is_expired(u.expires_at)
    assert u.is_expired(u.expires_at + timedelta(seconds=1))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (None, "upload.jpg"),
        ("   ", "upload.jpg"),
        ("../../etc/passwd", "passwd"),
        ("C:\\a\\b.png", "b.png"),
        ("we\x00ird\x07\nname.jpg", "weirdname.jpg"),
        ("..", "upload.jpg"),
        (".", "upload.jpg"),
        ("a/", "upload.jpg"),
        ("  spaced.jpg  ", "spaced.jpg"),
        ("e\u0301.jpg", "\u00e9.jpg"),
    ],
)
def test_sanitize_filename(name: str | None, expected: str) -> None:
    assert sanitize_filename(name, "jpg") == expected


def test_sanitize_filename_cuts_to_255() -> None:
    assert len(sanitize_filename("a" * 300 + ".jpg", "jpg")) == 255


def test_upload_id_pattern() -> None:
    assert UPLOAD_ID_RE.fullmatch("upl_doesnotexist0000000000")
    assert not UPLOAD_ID_RE.fullmatch("upl_short")
    assert not UPLOAD_ID_RE.fullmatch("upl_doesnotexist0000000000\n")
