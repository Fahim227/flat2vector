from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Integer, Numeric, Text, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.features.jobs.adapters.sql_repository import SqlJobsUnitOfWork
from app.features.sketch_jobs.domain import ALL_STYLES, AiUsage, SketchOption, SketchStyle
from app.shared.db.base import Base


class SketchOptionRow(Base):
    __tablename__ = "sketch_options"
    __table_args__ = (UniqueConstraint("job_id", "style", name="uq_sketch_options_job_id_style"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    job_id: Mapped[str] = mapped_column(Text, ForeignKey("jobs.id", ondelete="CASCADE"))
    style: Mapped[str] = mapped_column(Text)
    storage_key: Mapped[str] = mapped_column(Text)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def _to_row(option: SketchOption) -> SketchOptionRow:
    return SketchOptionRow(
        id=option.id,
        job_id=option.job_id,
        style=option.style.value,
        storage_key=option.storage_key,
        width=option.width,
        height=option.height,
        created_at=option.created_at,
    )


def _to_domain(row: SketchOptionRow) -> SketchOption:
    return SketchOption(
        id=row.id,
        job_id=row.job_id,
        style=SketchStyle(row.style),
        storage_key=row.storage_key,
        width=row.width,
        height=row.height,
        created_at=row.created_at,
    )


class SqlSketchOptionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, option: SketchOption) -> None:
        self._session.add(_to_row(option))

    async def get(self, option_id: str) -> SketchOption | None:
        row = await self._session.get(SketchOptionRow, option_id)
        return _to_domain(row) if row is not None else None

    async def get_for_style(self, job_id: str, style: SketchStyle) -> SketchOption | None:
        row = (
            await self._session.execute(
                select(SketchOptionRow).where(
                    SketchOptionRow.job_id == job_id, SketchOptionRow.style == style.value
                )
            )
        ).scalar_one_or_none()
        return _to_domain(row) if row is not None else None

    async def list_for_job(self, job_id: str) -> list[SketchOption]:
        rows = (
            await self._session.execute(select(SketchOptionRow).where(SketchOptionRow.job_id == job_id))
        ).scalars()
        order = {s: i for i, s in enumerate(ALL_STYLES)}
        return sorted((_to_domain(r) for r in rows), key=lambda o: order[o.style])


class SqlSketchUnitOfWork(SqlJobsUnitOfWork):
    options: SqlSketchOptionRepository

    async def __aenter__(self) -> "SqlSketchUnitOfWork":
        await super().__aenter__()
        self.options = SqlSketchOptionRepository(self.session)
        return self


class AiUsageDailyRow(Base):
    __tablename__ = "ai_usage_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4))


class SqlAiUsageRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert(self, usage: AiUsage) -> None:
        values = {"day": usage.day, "calls": usage.calls, "estimated_cost_usd": usage.estimated_cost_usd}
        stmt = pg_insert(AiUsageDailyRow).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["day"],
            set_={"calls": stmt.excluded.calls, "estimated_cost_usd": stmt.excluded.estimated_cost_usd},
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()
