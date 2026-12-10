from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.features.vector_jobs.service import CreateVectorJob


class UploadSourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["upload"]
    upload_id: str


class CreateVectorJobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: UploadSourceIn

    def to_command(self, ip_hash: str) -> CreateVectorJob:
        return CreateVectorJob(upload_id=self.source.upload_id, client_ip_hash=ip_hash)
