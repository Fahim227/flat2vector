from typing import Protocol

from app.features.jobs.ports import ProgressCallback
from app.features.vector_jobs.domain import (
    ExportFormat,
    ExportInput,
    SourceImage,
    SourceRef,
    VectorOptions,
    VectorOutput,
)


class Vectorizer(Protocol):
    async def vectorize(
        self, image: bytes, extension: str, options: VectorOptions, on_progress: ProgressCallback
    ) -> VectorOutput:
        """Raises VectorizerUnavailable (could not start: script missing, temp dir, spawn),
        VectorizeFailed or VectorizeTimeout and enforces its own timeout.

        An exception raised by on_progress propagates unchanged, after the subprocess is killed.
        """
        ...


class SourceImageResolver(Protocol):
    async def resolve(self, source: SourceRef) -> SourceImage:
        """Raises NotFound("Upload not found") or NotFound("Sketch option not found").

        For a malformed, unknown or expired source.
        """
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
