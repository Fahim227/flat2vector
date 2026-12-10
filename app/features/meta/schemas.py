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
