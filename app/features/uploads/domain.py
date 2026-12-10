import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self

from app.shared.errors import DomainError

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MIN_SIDE, MAX_SIDE = 256, 8000
MAX_PIXELS = 40_000_000
MIN_CONFIDENCE = 0.55  # below this, detected_kind is UNKNOWN (information only)
UPLOAD_ID_RE = re.compile(r"^upl_[0-9A-Za-z]{22}$")
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}
PREVIEW_CONTENT_TYPE = "image/webp"


class DeclaredKind(StrEnum):
    """The user's choice at upload time."""

    FLAT_SKETCH = "flat_sketch"
    PHOTO = "photo"


class ImageKind(StrEnum):
    """Classifier output (information only)."""

    PHOTO = "photo"
    FLAT_SKETCH = "flat_sketch"
    UNKNOWN = "unknown"


class SuggestedFlow(StrEnum):
    SKETCH = "sketch"
    VECTOR = "vector"


class FileTooLarge(DomainError):
    code = "file_too_large"
    title = "File too large"
    status = 413


class UnsupportedMediaType(DomainError):
    code = "unsupported_media_type"
    title = "Unsupported media type"
    status = 415


class InvalidImage(DomainError):
    code = "invalid_image"
    title = "Invalid image"
    status = 400


def decide_kind(kind: ImageKind, confidence: float) -> ImageKind:
    return ImageKind.UNKNOWN if confidence < MIN_CONFIDENCE else kind


def suggested_flow(declared: DeclaredKind) -> SuggestedFlow:
    """A flat sketch is traced to a vector; a photo first becomes an AI flat sketch."""
    if declared is DeclaredKind.FLAT_SKETCH:
        return SuggestedFlow.VECTOR
    return SuggestedFlow.SKETCH


def sanitize_filename(name: str | None, ext: str) -> str:
    fallback = f"upload.{ext}"
    if name is None or name.strip() == "":
        return fallback
    name = re.split(r"[/\\]", name)[-1]
    name = unicodedata.normalize("NFC", name)
    name = "".join(ch for ch in name if not unicodedata.category(ch).startswith("C"))
    name = name.strip()
    if name in ("", ".", ".."):
        return fallback
    return name[:255]


@dataclass(frozen=True)
class Upload:
    id: str
    storage_key: str
    filename: str
    content_type: str
    size_bytes: int
    width: int
    height: int
    declared_kind: DeclaredKind
    detected_kind: ImageKind
    kind_confidence: float
    sha256: str
    client_ip_hash: str
    created_at: datetime
    expires_at: datetime

    @property
    def preview_key(self) -> str:
        return f"uploads/{self.id}/preview.webp"

    @property
    def suggested_flow(self) -> SuggestedFlow:
        return suggested_flow(self.declared_kind)

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    @classmethod
    def new(
        cls,
        *,
        id: str,
        filename: str | None,
        content_type: str,
        size_bytes: int,
        width: int,
        height: int,
        declared_kind: DeclaredKind,
        kind: ImageKind,
        confidence: float,
        sha256: str,
        client_ip_hash: str,
        now: datetime,
        ttl: timedelta,
    ) -> Self:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence must be within [0, 1]")
        if content_type not in EXTENSIONS:
            raise ValueError(f"unsupported content type: {content_type}")
        ext = EXTENSIONS[content_type]
        created_at = now.replace(microsecond=0)
        return cls(
            id=id,
            storage_key=f"uploads/{id}/original.{ext}",
            filename=sanitize_filename(filename, ext),
            content_type=content_type,
            size_bytes=size_bytes,
            width=width,
            height=height,
            declared_kind=declared_kind,
            detected_kind=decide_kind(kind, confidence),
            kind_confidence=confidence,
            sha256=sha256,
            client_ip_hash=client_ip_hash,
            created_at=created_at,
            expires_at=created_at + ttl,
        )
