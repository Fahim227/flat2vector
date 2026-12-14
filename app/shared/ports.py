from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self


class ObjectNotFound(LookupError):
    """Raised by ObjectStorage.get when the key does not exist (every adapter)."""


class ObjectDeleteFailed(Exception):
    """Raised by ObjectStorage.delete_prefix when the store refused to delete some keys."""


def validate_prefix(prefix: str) -> None:
    """Raise ValueError for an empty prefix, a leading '/' or a '..' segment (delete_prefix guard)."""
    if prefix == "" or prefix.startswith("/") or ".." in prefix.split("/"):
        raise ValueError("invalid prefix")


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None:
        """Store ``data`` under ``key``; overwrites an existing object."""
        ...

    async def get(self, key: str) -> bytes:
        """Return the object bytes; raises ObjectNotFound if the key does not exist."""
        ...

    async def delete_prefix(self, prefix: str) -> int:
        """Delete every object whose key starts with prefix; return how many. Idempotent (0 when none).

        Raises ValueError for an empty prefix or one with '..' or a leading '/'. Raises ObjectDeleteFailed.
        """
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


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int  # after this hit; 0 when denied
    reset_at: datetime  # when the oldest counted hit leaves the window (UTC)
    retry_after_s: int  # 0 when allowed, >= 1 when denied
    degraded: bool = False  # True when the store was down and the hit was allowed blindly


class RateLimiter(Protocol):
    async def hit(self, bucket: str, key: str) -> RateLimitDecision:
        """Count one hit for key in bucket if under the limit. A denied hit is not counted."""
        ...
