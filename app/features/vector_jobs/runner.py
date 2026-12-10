from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from app.features.jobs.domain import Job
from app.features.jobs.ports import JobsUnitOfWork, ProgressCallback
from app.features.jobs.runner import JobRunner
from app.features.vector_jobs.domain import (
    SVG_CONTENT_TYPE,
    ExportFormat,
    SourceUnavailable,
    VectorOptions,
    result_key,
)
from app.features.vector_jobs.ports import SourceImageResolver, Vectorizer
from app.shared.errors import NotFound
from app.shared.ports import Clock, ObjectNotFound, ObjectStorage


class VectorJobRunner(JobRunner):
    def __init__(
        self,
        *,
        uow: Callable[[], JobsUnitOfWork],
        clock: Clock,
        resolver: SourceImageResolver,
        storage: ObjectStorage,
        vectorizer: Vectorizer,
    ) -> None:
        super().__init__(uow, clock)
        self._resolver = resolver
        self._storage = storage
        self._vectorizer = vectorizer

    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        try:
            source = await self._resolver.resolve(job.upload_id)
            image = await self._storage.get(source.storage_key)
        except (NotFound, ObjectNotFound):
            raise SourceUnavailable("The source image is no longer available.") from None
        extension = PurePosixPath(source.storage_key).suffix.lstrip(".")
        out = await self._vectorizer.vectorize(image, extension, VectorOptions(), progress)  # B4: from params
        key = result_key(job.id, ExportFormat.SVG.value)
        await self._storage.put(key, out.svg.encode("utf-8"), SVG_CONTENT_TYPE)
        return {"files": {ExportFormat.SVG.value: key}, "layers": out.layers, "accuracy": out.accuracy}
