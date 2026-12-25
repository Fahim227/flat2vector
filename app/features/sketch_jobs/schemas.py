from datetime import UTC, datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.features.sketch_jobs.domain import (
    ALL_STYLES,
    GarmentType,
    SketchOption,
    SketchParams,
    SketchStyle,
)
from app.features.sketch_jobs.service import CreateSketchJob


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class CreateSketchJobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    upload_id: str
    garment_type: GarmentType = Field(
        GarmentType.AUTO, description="Garment in the photo; auto = let the AI decide"
    )
    styles: list[SketchStyle] = Field(
        default_factory=lambda: list(ALL_STYLES),
        min_length=1,
        max_length=3,
        description="Sketch styles to generate, 1-3; one AI image each",
    )

    @field_validator("styles")
    @classmethod
    def _no_duplicates(cls, value: list[SketchStyle]) -> list[SketchStyle]:
        if len(set(value)) != len(value):
            raise ValueError("styles must not contain duplicates")
        return value

    def to_command(
        self, ip_hash: str, idempotency_key: str | None = None, client_id_hash: str | None = None
    ) -> CreateSketchJob:
        return CreateSketchJob(
            upload_id=self.upload_id,
            client_ip_hash=ip_hash,
            params=SketchParams(self.garment_type, tuple(self.styles)),
            idempotency_key=idempotency_key,
            client_id_hash=client_id_hash,
        )


class SketchOptionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    job_id: str
    style: str
    image_url: str
    width: int
    height: int
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return _iso(value)

    @classmethod
    def from_domain(cls, option: SketchOption, image_url: str) -> Self:
        return cls(
            id=option.id,
            job_id=option.job_id,
            style=option.style.value,
            image_url=image_url,
            width=option.width,
            height=option.height,
            created_at=option.created_at,
        )
