import asyncio
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any, ClassVar

import structlog

from app.features.jobs.domain import Job
from app.features.jobs.ports import CancelFlags, JobMetrics, JobsUnitOfWork, ProgressBus, ProgressCallback
from app.features.jobs.runner import JobRunner
from app.features.jobs.stopping import CANCEL_POLL_S
from app.features.vector_jobs.domain import (
    EXPORTING,
    LOADING_SOURCE,
    RESULT_SAVE_FAILED,
    SAVING_FILES,
    SOURCE_LOAD_FAILED,
    STARTING_VECTORIZER,
    VECTOR_STAGE_MESSAGES,
    ExportFormat,
    ExportInput,
    SourceRef,
    SourceUnavailable,
    StorageUnavailable,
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

log = structlog.get_logger(__name__)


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
        progress(*LOADING_SOURCE)
        try:
            source = await self._resolver.resolve(SourceRef.for_job(job.upload_id, job.sketch_option_id))
        except NotFound:
            raise SourceUnavailable("The source image is no longer available.") from None
        try:
            image = await self._storage.get(source.storage_key)
        except ObjectNotFound:
            raise SourceUnavailable("The source image is no longer available.") from None
        except Exception:
            log.error("source_download_failed", storage_key=source.storage_key, exc_info=True)
            raise StorageUnavailable(SOURCE_LOAD_FAILED) from None
        extension = PurePosixPath(source.storage_key).suffix.lstrip(".")
        options = VectorOptions.from_params(job.params.get("options"))
        await self.checkpoint(job)
        progress(*STARTING_VECTORIZER)
        out = await self._vectorizer.vectorize(image, extension, options, progress)
        progress(*EXPORTING)
        layers = layer_summary(out.layers)
        garments = out.layers.get("garments")
        outputs: list[tuple[ExportFormat, str, bytes]] = []
        produced: dict[ExportFormat, bytes] = {}
        for fmt in export_order(options.formats):
            await self.checkpoint(job)
            exporter = self._exporters.get(fmt)
            data = await asyncio.to_thread(
                exporter.export,
                ExportInput(
                    job.id, out.svg, layers, garments, out.accuracy, MappingProxyType(dict(produced))
                ),
            )
            outputs.append((fmt, exporter.content_type, data))
            if fmt is not ExportFormat.ZIP:
                produced[fmt] = data
        progress(*SAVING_FILES)
        files: dict[ExportFormat, str] = {}
        for fmt, content_type, data in outputs:
            await self.checkpoint(job)
            key = result_key(job.id, fmt.value)
            try:
                await self._storage.put(key, data, content_type)
            except Exception:
                log.error("result_upload_failed", format=fmt.value, storage_key=key, exc_info=True)
                raise StorageUnavailable(RESULT_SAVE_FAILED) from None
            files[fmt] = key
        return build_result(files, out)

    async def discard(self, job: Job) -> None:
        await self._storage.delete_prefix(result_prefix(job.id))
