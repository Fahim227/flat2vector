from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.db.uow import SqlUnitOfWork

_DELETE_EXPIRED_JOBS = text(
    """
    DELETE FROM jobs WHERE id IN (
      SELECT id FROM jobs WHERE expires_at < :now ORDER BY expires_at LIMIT :limit FOR UPDATE SKIP LOCKED
    ) RETURNING id
    """
)

_DELETE_EXPIRED_UPLOADS = text(
    """
    DELETE FROM uploads WHERE id IN (
      SELECT u.id FROM uploads u
      WHERE u.expires_at < :now AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.upload_id = u.id)
      ORDER BY u.expires_at LIMIT :limit FOR UPDATE SKIP LOCKED
    ) RETURNING id
    """
)


class SqlRetentionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete_expired_jobs(self, now: datetime, limit: int) -> list[str]:
        result = await self._session.execute(_DELETE_EXPIRED_JOBS, {"now": now, "limit": limit})
        return [row[0] for row in result]

    async def delete_expired_uploads(self, now: datetime, limit: int) -> list[str]:
        result = await self._session.execute(_DELETE_EXPIRED_UPLOADS, {"now": now, "limit": limit})
        return [row[0] for row in result]


class SqlRetentionUnitOfWork(SqlUnitOfWork):
    retention: SqlRetentionRepository

    async def __aenter__(self) -> "SqlRetentionUnitOfWork":
        await super().__aenter__()
        self.retention = SqlRetentionRepository(self.session)
        return self
