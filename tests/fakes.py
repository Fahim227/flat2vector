import asyncio
import copy
import itertools
from collections.abc import Callable
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from app.features.jobs.domain import Job
from app.features.jobs.ports import ProgressCallback
from app.features.uploads.domain import ImageKind, Upload
from app.features.vector_jobs.domain import SourceImage, VectorOptions, VectorOutput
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


class FakeJobQueue:
    def __init__(self, store: JobStore) -> None:
        self._store = store
        self.enqueued: list[tuple[str, bool]] = []

    def enqueue(self, job: Job) -> None:
        self.enqueued.append((job.id, job.id in self._store.jobs))


class FakeSourceResolver:
    def __init__(self, sources: dict[str, SourceImage] | None = None) -> None:
        self.sources = sources if sources is not None else {}

    async def resolve(self, upload_id: str) -> SourceImage:
        try:
            return self.sources[upload_id]
        except KeyError:
            raise NotFound("Upload not found") from None


class FakeVectorizer:
    def __init__(
        self,
        output: VectorOutput | None = None,
        *,
        raises: Exception | None = None,
        on_call: Callable[[], Any] | None = None,
    ) -> None:
        self.output = output or VectorOutput(svg="<svg/>", layers={"garments": 1}, accuracy=None)
        self.raises = raises
        self.on_call = on_call
        self.calls: list[tuple[bytes, str, VectorOptions]] = []

    async def vectorize(
        self, image: bytes, extension: str, options: VectorOptions, on_progress: ProgressCallback
    ) -> VectorOutput:
        self.calls.append((image, extension, options))
        on_progress("ink", 5)
        on_progress("curves", 60)
        if self.on_call is not None:
            result = self.on_call()
            if asyncio.iscoroutine(result):
                await result
        if self.raises is not None:
            raise self.raises
        on_progress("done", 100)
        return self.output


class FakeCelery:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_task(self, name: str, **kwargs: Any) -> None:
        self.sent.append({"name": name, **kwargs})
