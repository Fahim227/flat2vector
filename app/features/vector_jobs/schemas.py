from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.features.vector_jobs.domain import ALL_FORMATS, ExportFormat, SourceRef, VectorOptions
from app.features.vector_jobs.service import CreateVectorJob


class UploadSourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["upload"]
    upload_id: str


class SketchOptionSourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["sketch_option"]
    sketch_option_id: str


class VectorOptionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detect_stitching: StrictBool = Field(True, description="Rebuild dashed top-stitching as dashed paths")
    separate_hardware: StrictBool = Field(
        True, description="Zippers and buttons as their own groups (false: traced as plain lines)"
    )
    keep_line_weights: StrictBool = Field(
        False, description="Keep each line's measured width instead of one weight per layer"
    )
    formats: list[ExportFormat] = Field(
        default_factory=lambda: list(ALL_FORMATS),
        min_length=1,
        description="Files to produce; zip bundles the others",
    )

    @field_validator("formats")
    @classmethod
    def _no_duplicates(cls, value: list[ExportFormat]) -> list[ExportFormat]:
        if len(set(value)) != len(value):
            raise ValueError("formats must not contain duplicates")
        return value

    def to_domain(self) -> VectorOptions:
        return VectorOptions(
            detect_stitching=self.detect_stitching,
            separate_hardware=self.separate_hardware,
            keep_line_weights=self.keep_line_weights,
            formats=tuple(self.formats),
        )


class CreateVectorJobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Annotated[UploadSourceIn | SketchOptionSourceIn, Field(discriminator="type")]
    options: VectorOptionsIn = Field(default_factory=VectorOptionsIn)

    def to_command(
        self, ip_hash: str, idempotency_key: str | None = None, client_id_hash: str | None = None
    ) -> CreateVectorJob:
        source = (
            SourceRef.upload(self.source.upload_id)
            if isinstance(self.source, UploadSourceIn)
            else SourceRef.sketch_option(self.source.sketch_option_id)
        )
        return CreateVectorJob(
            source=source,
            client_ip_hash=ip_hash,
            options=self.options.to_domain(),
            idempotency_key=idempotency_key,
            client_id_hash=client_id_hash,
        )
