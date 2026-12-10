from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.shared.http.problem import ProblemOut


class HealthOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]


class ChecksOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database: Literal["up", "down"]
    redis: Literal["up", "down"]
    storage: Literal["up", "down"]
    worker: Literal["up", "down"]


class ReadinessOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    checks: ChecksOut


class ReadinessProblemOut(ProblemOut):
    model_config = ConfigDict(extra="forbid")

    checks: ChecksOut


class VectorOptionDefaultsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detect_stitching: bool
    separate_hardware: bool
    keep_line_weights: bool
    formats: list[str]


class VectorOptionsConfigOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    defaults: VectorOptionDefaultsOut
    formats: list[str]


class SketchJobsConfigOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    styles: list[str]
    default_styles: list[str]
    garment_types: list[str]
    default_garment_type: str


class ConfigOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vector_options: VectorOptionsConfigOut
    sketch_jobs: SketchJobsConfigOut
