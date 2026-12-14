from datetime import datetime
from typing import Protocol

from app.shared.ports import UnitOfWork


class RetentionRepository(Protocol):
    async def delete_expired_jobs(self, now: datetime, limit: int) -> list[str]:
        """Delete up to limit jobs with expires_at < now (rows locked elsewhere are skipped).

        Returns their ids.

        Sketch options cascade; vector jobs pointing at a deleted option get sketch_option_id NULL.
        """
        ...

    async def delete_expired_uploads(self, now: datetime, limit: int) -> list[str]:
        """Same for uploads with expires_at < now that no job references any more."""
        ...


class RetentionUnitOfWork(UnitOfWork, Protocol):
    @property
    def retention(self) -> RetentionRepository: ...
