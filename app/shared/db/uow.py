from collections.abc import Callable
from types import TracebackType
from typing import Self

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

log = structlog.get_logger(__name__)


class SqlUnitOfWork:
    session: AsyncSession

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._after_commit: list[Callable[[], None]] = []

    async def __aenter__(self) -> Self:
        self.session = self._session_factory()
        self._after_commit = []
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._after_commit.clear()
        try:
            await self.session.rollback()  # a no-op after commit
        finally:
            await self.session.close()

    def after_commit(self, fn: Callable[[], None]) -> None:
        self._after_commit.append(fn)

    async def commit(self) -> None:
        await self.session.commit()
        callbacks, self._after_commit = self._after_commit, []
        first_error: Exception | None = None
        for fn in callbacks:
            try:
                fn()
            except Exception as exc:
                log.error("after_commit_failed", exc_info=True)
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error
