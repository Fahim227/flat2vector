from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.features.vector_jobs.domain import ALL_FORMATS, ExportFormat, VectorOptions
from app.features.vector_jobs.service import CreateVectorJob


class UploadSourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["upload"]
    upload_id: str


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

    source: UploadSourceIn
    options: VectorOptionsIn = Field(default_factory=VectorOptionsIn)

    def to_command(self, ip_hash: str) -> CreateVectorJob:
        return CreateVectorJob(
            upload_id=self.source.upload_id, client_ip_hash=ip_hash, options=self.options.to_domain()
        )
