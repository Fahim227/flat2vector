import asyncio
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any, ClassVar

from app.features.jobs.domain import Job
from app.features.jobs.ports import CancelFlags, JobMetrics, JobsUnitOfWork, ProgressBus, ProgressCallback
from app.features.jobs.runner import JobRunner
from app.features.jobs.stopping import CANCEL_POLL_S
from app.features.vector_jobs.domain import (
    VECTOR_STAGE_MESSAGES,
    ExportFormat,
    ExportInput,
    SourceRef,
    SourceUnavailable,
    VectorOptions,
    build_result,
    export_order,
    layer_summary,
    result_key,
    result_prefix,
)
from app.features.vector_jobs.ports import ExporterLookup, SourceImageResolver, Vectorizer
from app.shared.errors import NotFound
from app.shared.ports import Clock, ObjectNotFound, ObjectStorage


class VectorJobRunner(JobRunner):
    stage_messages: ClassVar[Mapping[str, str]] = VECTOR_STAGE_MESSAGES

    def __init__(
        self,
        *,
        uow: Callable[[], JobsUnitOfWork],
        clock: Clock,
        bus: ProgressBus,
        resolver: SourceImageResolver,
        storage: ObjectStorage,
        vectorizer: Vectorizer,
        exporters: ExporterLookup,
        flags: CancelFlags,
        metrics: JobMetrics | None = None,
        cancel_poll_s: float = CANCEL_POLL_S,
        publish_interval_s: float = 0.25,
        save_interval_s: float = 1.0,
    ) -> None:
        super().__init__(
            uow,
            clock,
            bus,
            flags=flags,
            metrics=metrics,
            cancel_poll_s=cancel_poll_s,
            publish_interval_s=publish_interval_s,
            save_interval_s=save_interval_s,
        )
        self._resolver = resolver
        self._storage = storage
        self._vectorizer = vectorizer
        self._exporters = exporters

    async def execute(self, job: Job, progress: ProgressCallback) -> dict[str, Any]:
        try:
            source = await self._resolver.resolve(SourceRef.for_job(job.upload_id, job.sketch_option_id))
            image = await self._storage.get(source.storage_key)
        except (NotFound, ObjectNotFound):
            raise SourceUnavailable("The source image is no longer available.") from None
        extension = PurePosixPath(source.storage_key).suffix.lstrip(".")
        options = VectorOptions.from_params(job.params.get("options"))
        await self.checkpoint(job)
        out = await self._vectorizer.vectorize(image, extension, options, progress)
        progress("exporting", 90)
        layers = layer_summary(out.layers)
        garments = out.layers.get("garments")
        produced: dict[ExportFormat, bytes] = {}
        files: dict[ExportFormat, str] = {}
        for fmt in export_order(options.formats):
            await self.checkpoint(job)
            exporter = self._exporters.get(fmt)
            data = await asyncio.to_thread(
                exporter.export,
                ExportInput(
                    job.id, out.svg, layers, garments, out.accuracy, MappingProxyType(dict(produced))
                ),
            )
            key = result_key(job.id, fmt.value)
            await self._storage.put(key, data, exporter.content_type)
            files[fmt] = key
            if fmt is not ExportFormat.ZIP:
                produced[fmt] = data
        return build_result(files, out)

    async def discard(self, job: Job) -> None:
        await self._storage.delete_prefix(result_prefix(job.id))
