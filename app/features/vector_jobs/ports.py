from typing import Protocol

from app.features.jobs.ports import ProgressCallback
from app.features.vector_jobs.domain import SourceImage, VectorOptions, VectorOutput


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
