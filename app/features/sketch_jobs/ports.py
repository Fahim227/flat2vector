from typing import Protocol

from app.features.jobs.ports import JobsUnitOfWork
from app.features.sketch_jobs.domain import PhotoSource, SketchOption, SketchStyle


class SketchGenerator(Protocol):
    async def generate(self, image: bytes, mime_type: str, style: SketchStyle, prompt: str) -> bytes:
        """Return the raw image bytes of one sketch.

        Raises only SketchGenerationError subclasses and enforces its own timeout.
        """
        ...


class SketchOptionRepository(Protocol):
    async def add(self, option: SketchOption) -> None: ...

    async def get(self, option_id: str) -> SketchOption | None: ...

    async def get_for_style(self, job_id: str, style: SketchStyle) -> SketchOption | None: ...

    async def list_for_job(self, job_id: str) -> list[SketchOption]:
        """Canonical style order."""
        ...


class SketchUnitOfWork(JobsUnitOfWork, Protocol):
    @property
    def options(self) -> SketchOptionRepository: ...


class PhotoResolver(Protocol):
    async def resolve(self, upload_id: str) -> PhotoSource:
        """Raises NotFound("Upload not found") for a malformed, unknown or expired upload."""
        ...
