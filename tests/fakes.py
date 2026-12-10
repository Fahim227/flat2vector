import asyncio
import itertools
from collections.abc import Callable
from datetime import datetime
from types import TracebackType
from typing import Self

from app.features.uploads.domain import ImageKind, Upload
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

    def signed_url(self, key: str, ttl_seconds: int = 900) -> str:
        return f"https://signed.test/{key}?ttl={ttl_seconds}"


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

    async def commit(self) -> None:
        for upload in self.uploads.pending:
            self._store.uploads[upload.id] = upload
        self.uploads.pending.clear()
        self._store.committed += 1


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
