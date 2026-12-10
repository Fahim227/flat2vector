from collections.abc import Callable
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self


class ObjectNotFound(LookupError):
    """Raised by ObjectStorage.get when the key does not exist (every adapter)."""


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None:
        """Store ``data`` under ``key``; overwrites an existing object."""
        ...

    async def get(self, key: str) -> bytes:
        """Return the object bytes; raises ObjectNotFound if the key does not exist."""
        ...


class UrlSigner(Protocol):
    def signed_url(self, key: str, ttl_seconds: int = 900, *, download_name: str | None = None) -> str:
        """Return a time-limited URL for ``key``. No I/O.

        With ``download_name`` the store answers ``Content-Disposition: attachment; filename="<name>"``.
        """
        ...


class Clock(Protocol):
    def now(self) -> datetime:
        """Timezone-aware UTC."""
        ...


class IdFactory(Protocol):
    def new(self, prefix: str) -> str:
        """``<prefix>_`` followed by 22 base62 characters."""
        ...


class UnitOfWork(Protocol):
    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    def after_commit(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` after a successful commit (never when the commit fails or is not reached)."""
        ...
