from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, field_serializer

from app.features.uploads.service import UploadView


class UploadOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    filename: str
    content_type: Literal["image/jpeg", "image/png"]
    size_bytes: int
    width: int
    height: int
    declared_kind: Literal["flat_sketch", "photo"]
    detected_kind: Literal["photo", "flat_sketch", "unknown"]
    kind_confidence: float
    suggested_flow: Literal["sketch", "vector"]
    preview_url: str
    expires_at: datetime

    @field_serializer("expires_at")
    def _serialize_expires_at(self, value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    @classmethod
    def from_view(cls, view: UploadView) -> Self:
        u = view.upload
        return cls.model_validate(
            {
                "id": u.id,
                "filename": u.filename,
                "content_type": u.content_type,
                "size_bytes": u.size_bytes,
                "width": u.width,
                "height": u.height,
                "declared_kind": u.declared_kind.value,
                "detected_kind": u.detected_kind.value,
                "kind_confidence": round(u.kind_confidence, 2),
                "suggested_flow": u.suggested_flow.value,
                "preview_url": view.preview_url,
                "expires_at": u.expires_at,
            }
        )
