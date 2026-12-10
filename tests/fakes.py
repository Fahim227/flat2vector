import asyncio
import copy
import dataclasses
import itertools
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from app.features.jobs.domain import Job, ProgressEvent
from app.features.jobs.ports import ProgressCallback, ProgressSubscription
from app.features.sketch_jobs.adapters.fake import render_fake_sketch
from app.features.sketch_jobs.domain import ALL_STYLES, PhotoSource, SketchOption, SketchStyle
from app.features.uploads.domain import ImageKind, Upload
from app.features.vector_jobs.domain import (
    ExportFormat,
    ExportInput,
    SourceImage,
    SourceKind,
    SourceRef,
    UnsupportedFormat,
    VectorOptions,
    VectorOutput,
)
from app.features.vector_jobs.ports import Exporter
from app.shared.errors import NotFound
from app.shared.ports import ObjectNotFound


class FakeCheck:
    def __init__(
        self,
        name: str,
        *,
        healthy: bool = True,
        raises: Exception | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self._name = name
        self._healthy = healthy
        self._raises = raises
        self._delay_s = delay_s

    @property
    def name(self) -> str:
        return self._name

    async def check(self) -> bool:
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        if self._raises is not None:
            raise self._raises
        return self._healthy


class SequenceIds:
    def __init__(self, prefix: str = "req_test_") -> None:
        self._prefix = prefix
        self._counter = itertools.count(1)

    def __call__(self) -> str:
        return f"{self._prefix}{next(self._counter)}"


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def set(self, now: datetime) -> None:
        self._now = now


class FakeIds:
    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def new(self, prefix: str) -> str:
        return f"{prefix}_" + str(next(self._counter)).zfill(22)


class InMemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get(self, key: str) -> bytes:
        try:
            return self.objects[key][0]
        except KeyError:
            raise ObjectNotFound(key) from None

    def signed_url(self, key: str, ttl_seconds: int = 900, *, download_name: str | None = None) -> str:
        url = f"https://signed.test/{key}?ttl={ttl_seconds}"
        return url if download_name is None else f"{url}&download={download_name}"


class InMemoryUploadRepository:
    def __init__(self, store: dict[str, Upload]) -> None:
        self._store = store
        self.pending: list[Upload] = []
        self.get_calls = 0

    async def add(self, upload: Upload) -> None:
        self.pending.append(upload)

    async def get(self, upload_id: str) -> Upload | None:
        self.get_calls += 1
        return self._store.get(upload_id)


class UploadStore:
    """Shared state behind the fake unit of work, so tests can inspect it."""

    def __init__(self) -> None:
        self.uploads: dict[str, Upload] = {}
        self.committed = 0
        self.opened = 0


class FakeUploadsUoW:
    def __init__(self, store: UploadStore) -> None:
        self._store = store
        self.uploads = InMemoryUploadRepository(store.uploads)
        self._after_commit: list[Callable[[], None]] = []

    async def __aenter__(self) -> Self:
        self._store.opened += 1
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.uploads.pending.clear()  # an exit without commit discards pending adds
        self._after_commit.clear()

    def after_commit(self, fn: Callable[[], None]) -> None:
        self._after_commit.append(fn)

    async def commit(self) -> None:
        for upload in self.uploads.pending:
            self._store.uploads[upload.id] = upload
        self.uploads.pending.clear()
        self._store.committed += 1
        callbacks, self._after_commit = self._after_commit, []
        for fn in callbacks:
            fn()


def fake_uow_factory(store: UploadStore) -> Callable[[], FakeUploadsUoW]:
    return lambda: FakeUploadsUoW(store)


class FakeClassifier:
    def __init__(self, kind: ImageKind = ImageKind.FLAT_SKETCH, confidence: float = 0.94) -> None:
        self.kind = kind
        self.confidence = confidence
        self.calls: list[bytes] = []

    def classify(self, image: bytes) -> tuple[ImageKind, float]:
        self.calls.append(image)
        return self.kind, self.confidence


class JobStore:
    """Shared state behind the fake jobs unit of work."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.options: dict[str, SketchOption] = {}
        self.committed = 0
        self.fail_commit: Exception | None = None


class InMemoryJobRepository:
    def __init__(self, store: JobStore) -> None:
        self._store = store
        self.pending: dict[str, Job] = {}

    async def add(self, job: Job) -> None:
        self.pending[job.id] = copy.deepcopy(job)

    async def get(self, job_id: str, *, for_update: bool = False) -> Job | None:
        job = self._store.jobs.get(job_id)
        return copy.deepcopy(job) if job is not None else None

    async def save(self, job: Job) -> None:
        self.pending[job.id] = copy.deepcopy(job)


class FakeJobsUoW:
    def __init__(self, store: JobStore) -> None:
        self._store = store
        self.jobs = InMemoryJobRepository(store)
        self._after_commit: list[Callable[[], None]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.jobs.pending.clear()
        self._after_commit.clear()

    def after_commit(self, fn: Callable[[], None]) -> None:
        self._after_commit.append(fn)

    async def commit(self) -> None:
        if self._store.fail_commit is not None:
            raise self._store.fail_commit
        self._store.jobs.update(self.jobs.pending)
        self.jobs.pending.clear()
        self._store.committed += 1
        callbacks, self._after_commit = self._after_commit, []
        for fn in callbacks:
            fn()


def fake_jobs_uow_factory(store: JobStore) -> Callable[[], FakeJobsUoW]:
    return lambda: FakeJobsUoW(store)


class InMemorySketchOptionRepository:
    def __init__(self, store: JobStore) -> None:
        self._store = store
        self.pending: dict[str, SketchOption] = {}

    async def add(self, option: SketchOption) -> None:
        self.pending[option.id] = option

    async def get(self, option_id: str) -> SketchOption | None:
        return self._store.options.get(option_id)

    async def get_for_style(self, job_id: str, style: SketchStyle) -> SketchOption | None:
        for option in self._store.options.values():
            if option.job_id == job_id and option.style is style:
                return option
        return None

    async def list_for_job(self, job_id: str) -> list[SketchOption]:
        found = [o for o in self._store.options.values() if o.job_id == job_id]
        return sorted(found, key=lambda o: ALL_STYLES.index(o.style))


class FakeSketchUoW(FakeJobsUoW):
    def __init__(self, store: JobStore) -> None:
        super().__init__(store)
        self.options = InMemorySketchOptionRepository(store)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.options.pending.clear()
        await super().__aexit__(exc_type, exc, tb)

    async def commit(self) -> None:
        if self._store.fail_commit is not None:
            raise self._store.fail_commit
        self._store.options.update(self.options.pending)
        self.options.pending.clear()
        await super().commit()


def fake_sketch_uow_factory(store: JobStore) -> Callable[[], FakeSketchUoW]:
    return lambda: FakeSketchUoW(store)


class FakePhotoResolver:
    def __init__(self, photos: dict[str, PhotoSource] | None = None) -> None:
        self.photos = photos if photos is not None else {}
        self.calls: list[str] = []

    async def resolve(self, upload_id: str) -> PhotoSource:
        self.calls.append(upload_id)
        try:
            return self.photos[upload_id]
        except KeyError:
            raise NotFound("Upload not found") from None


class ScriptedSketchGenerator:
    """Pops the next scripted item per style (an Exception is raised); empty = a fake drawing."""

    def __init__(self, script: dict[SketchStyle, list[bytes | Exception]] | None = None) -> None:
        self.script = script if script is not None else {}
        self.calls: list[tuple[str, SketchStyle, str]] = []
        self.images: list[bytes] = []

    async def generate(self, image: bytes, mime_type: str, style: SketchStyle, prompt: str) -> bytes:
        self.calls.append((mime_type, style, prompt))
        self.images.append(image)
        queue = self.script.get(style)
        if queue:
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return render_fake_sketch(style)


class FakeJobQueue:
    def __init__(self, store: JobStore) -> None:
        self._store = store
        self.enqueued: list[tuple[str, bool]] = []

    def enqueue(self, job: Job) -> None:
        self.enqueued.append((job.id, job.id in self._store.jobs))


class FakeSourceResolver:
    def __init__(self, sources: dict[str, SourceImage] | None = None) -> None:
        self.sources = sources if sources is not None else {}

    async def resolve(self, source: SourceRef) -> SourceImage:
        try:
            return self.sources[source.id]
        except KeyError:
            if source.kind is SourceKind.SKETCH_OPTION:
                raise NotFound("Sketch option not found") from None
            raise NotFound("Upload not found") from None


class FakeVectorizer:
    def __init__(
        self,
        output: VectorOutput | None = None,
        *,
        raises: Exception | None = None,
        on_call: Callable[[], Any] | None = None,
    ) -> None:
        self.output = output or VectorOutput(svg="<svg/>", layers={"garments": 1}, accuracy=0.999)
        self.raises = raises
        self.on_call = on_call
        self.calls: list[tuple[bytes, str, VectorOptions]] = []

    async def vectorize(
        self, image: bytes, extension: str, options: VectorOptions, on_progress: ProgressCallback
    ) -> VectorOutput:
        self.calls.append((image, extension, options))
        on_progress("ink", 5)
        on_progress("curves", 60)
        on_progress("writing", 85)
        if self.on_call is not None:
            result = self.on_call()
            if asyncio.iscoroutine(result):
                await result
        if self.raises is not None:
            raise self.raises
        return self.output


class FakeExporter:
    def __init__(
        self,
        fmt: ExportFormat,
        content_type: str,
        payload: bytes | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.format = fmt
        self.content_type = content_type
        self.payload = payload if payload is not None else f"{fmt}".encode()
        self.raises = raises
        self.calls: list[ExportInput] = []

    def export(self, data: ExportInput) -> bytes:
        self.calls.append(data)
        if self.raises is not None:
            raise self.raises
        return self.payload


class FakeExporterLookup:
    def __init__(self, exporters: list[FakeExporter]) -> None:
        self.exporters: dict[ExportFormat, Exporter] = {e.format: e for e in exporters}

    def get(self, fmt: ExportFormat) -> Exporter:
        try:
            return self.exporters[fmt]
        except KeyError:
            raise UnsupportedFormat(f"No exporter for format '{fmt}'.") from None


class FakeCelery:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_task(self, name: str, **kwargs: Any) -> None:
        self.sent.append({"name": name, **kwargs})


class FakeProgressSubscription:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[ProgressEvent | Exception] = asyncio.Queue()

    async def events(self, heartbeat_s: float) -> AsyncIterator[ProgressEvent | None]:
        while True:
            try:
                item = await asyncio.wait_for(self.queue.get(), heartbeat_s)
            except TimeoutError:
                yield None
                continue
            if isinstance(item, Exception):
                raise item
            yield item


class FakeProgressBus:
    def __init__(self) -> None:
        self.published: list[tuple[str, ProgressEvent]] = []
        self.fail_publish: Exception | None = None
        self.fail_last: Exception | None = None
        self.fail_subscribe: Exception | None = None
        self.active_subscriptions = 0
        self.on_subscribe: Callable[[str], Awaitable[None] | None] | None = None
        self._seqs: dict[str, int] = {}
        self._last: dict[str, ProgressEvent] = {}
        self._subs: dict[str, list[FakeProgressSubscription]] = {}
        self.on_publish: Callable[[str, ProgressEvent], Any] | None = None

    async def publish(self, job_id: str, event: ProgressEvent) -> ProgressEvent:
        if self.fail_publish is not None:
            raise self.fail_publish
        seq = self._seqs.get(job_id, 0) + 1
        self._seqs[job_id] = seq
        stamped = dataclasses.replace(event, seq=seq)
        self._last[job_id] = stamped
        self.published.append((job_id, stamped))
        if self.on_publish is not None:
            result = self.on_publish(job_id, stamped)
            if asyncio.iscoroutine(result):
                await result
        for sub in self._subs.get(job_id, []):
            sub.queue.put_nowait(stamped)
        return stamped

    async def last(self, job_id: str) -> ProgressEvent | None:
        if self.fail_last is not None:
            raise self.fail_last
        return self._last.get(job_id)

    @asynccontextmanager
    async def subscribe(self, job_id: str) -> AsyncIterator[ProgressSubscription]:
        if self.fail_subscribe is not None:
            raise self.fail_subscribe
        sub = FakeProgressSubscription()
        self._subs.setdefault(job_id, []).append(sub)
        self.active_subscriptions += 1
        try:
            if self.on_subscribe is not None:
                result = self.on_subscribe(job_id)
                if asyncio.iscoroutine(result):
                    await result
            yield sub
        finally:
            self._subs[job_id].remove(sub)
            self.active_subscriptions -= 1

    def seed_last(self, job_id: str, event: ProgressEvent) -> None:
        """Set ``last`` (and the seq counter) without notifying subscribers."""
        self._last[job_id] = event
        self._seqs[job_id] = max(self._seqs.get(job_id, 0), event.seq)

    def break_subscriptions(self, job_id: str, exc: Exception) -> None:
        for sub in self._subs.get(job_id, []):
            sub.queue.put_nowait(exc)

    def events_for(self, job_id: str) -> list[ProgressEvent]:
        return [ev for jid, ev in self.published if jid == job_id]
