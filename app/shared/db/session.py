from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.shared.config import Settings


def create_engine(settings: Settings, *, null_pool: bool = False) -> AsyncEngine:
    """``null_pool`` gives one connection per use: for short-lived engines such as a worker task's."""
    if null_pool:
        return create_async_engine(settings.database_url, poolclass=NullPool, connect_args={"timeout": 2})
    return create_async_engine(settings.database_url, pool_pre_ping=True, connect_args={"timeout": 2})


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
