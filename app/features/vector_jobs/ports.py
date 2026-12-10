from typing import Protocol

from app.features.jobs.ports import ProgressCallback
from app.features.vector_jobs.domain import (
    ExportFormat,
    ExportInput,
    SourceImage,
    VectorOptions,
    VectorOutput,
)


class Vectorizer(Protocol):
    async def vectorize(
        self, image: bytes, extension: str, options: VectorOptions, on_progress: ProgressCallback
    ) -> VectorOutput:
        """Raises only VectorizeFailed or VectorizeTimeout and enforces its own timeout."""
        ...


class SourceImageResolver(Protocol):
    async def resolve(self, upload_id: str) -> SourceImage:
        """Raises NotFound("Upload not found") for a malformed, unknown or expired upload."""
        ...


class Exporter(Protocol):
    @property
    def format(self) -> ExportFormat: ...

    @property
    def content_type(self) -> str: ...

    def export(self, data: ExportInput) -> bytes:
        """Sync and CPU-bound (the runner calls it in a thread). Raises only ExportFailed."""
        ...


class ExporterLookup(Protocol):
    def get(self, fmt: ExportFormat) -> Exporter:
        """Raises UnsupportedFormat for a format nobody registered."""
        ...
