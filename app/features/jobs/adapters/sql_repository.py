from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, SmallInteger, Text, select, text, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import DateTime

from app.features.jobs.domain import Job, JobError, JobListQuery, JobType
from app.features.jobs.ports import DuplicateIdempotencyKey
from app.features.jobs.state_machine import JobStatus
from app.shared.db.base import Base
from app.shared.db.uow import SqlUnitOfWork

IDEMPOTENCY_INDEX = "ix_jobs_client_ip_hash_idempotency_key"


class JobRow(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_status_created_at", "status", "created_at"),
        Index(IDEMPOTENCY_INDEX, "client_ip_hash", "idempotency_key", unique=True),
        Index(
            "ix_jobs_client_id_hash_created_at",
            "client_id_hash",
            "created_at",
            "id",
            postgresql_where=text("client_id_hash IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    stage: Mapped[str | None] = mapped_column(Text)
    progress: Mapped[int] = mapped_column(SmallInteger)
    # The FKs need UploadRow and SketchOptionRow in the same metadata; the container and
    # migrations/env.py import both.
    upload_id: Mapped[str] = mapped_column(Text, ForeignKey("uploads.id"))
    # use_alter breaks the jobs <-> sketch_options FK cycle for table sorting.
    sketch_option_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("sketch_options.id", ondelete="SET NULL", use_alter=True)
    )
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(Text)
    error_detail: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(SmallInteger)
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    request_hash: Mapped[str | None] = mapped_column(Text)
    client_ip_hash: Mapped[str] = mapped_column(Text)
    client_id_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


def _to_row(job: Job) -> JobRow:
    return JobRow(
        id=job.id,
        type=job.type.value,
        status=job.status.value,
        stage=job.stage,
        progress=job.progress,
        upload_id=job.upload_id,
        sketch_option_id=job.sketch_option_id,
        params=job.params,
        result=job.result,
        error_code=job.error.code if job.error else None,
        error_detail=job.error.detail if job.error else None,
        attempts=job.attempts,
        idempotency_key=job.idempotency_key,
        request_hash=job.request_hash,
        client_ip_hash=job.client_ip_hash,
        client_id_hash=job.client_id_hash,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        expires_at=job.expires_at,
    )


def _to_domain(row: JobRow) -> Job:
    return Job(
        id=row.id,
        type=JobType(row.type),
        status=JobStatus(row.status),
        stage=row.stage,
        progress=row.progress,
        upload_id=row.upload_id,
        params=row.params,
        result=row.result,
        error=JobError(row.error_code, row.error_detail or "") if row.error_code is not None else None,
        attempts=row.attempts,
        client_ip_hash=row.client_ip_hash,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        expires_at=row.expires_at,
        sketch_option_id=row.sketch_option_id,
        idempotency_key=row.idempotency_key,
        request_hash=row.request_hash,
        client_id_hash=row.client_id_hash,
    )


class SqlJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, job: Job) -> None:
        self._session.add(_to_row(job))

    async def get(self, job_id: str, *, for_update: bool = False) -> Job | None:
        row = await self._session.get(JobRow, job_id, with_for_update=for_update)
        return _to_domain(row) if row is not None else None

    async def save(self, job: Job) -> None:
        await self._session.merge(_to_row(job))

    async def find_by_idempotency(self, client_ip_hash: str, key: str) -> Job | None:
        row = (
            await self._session.execute(
                select(JobRow).where(JobRow.client_ip_hash == client_ip_hash, JobRow.idempotency_key == key)
            )
        ).scalar_one_or_none()
        return _to_domain(row) if row is not None else None

    async def list_jobs(self, query: JobListQuery, fetch: int) -> list[Job]:
        stmt = select(JobRow).where(JobRow.expires_at > query.now)
        if not query.all_owners:
            stmt = stmt.where(JobRow.client_id_hash == query.client_id_hash)
        if query.statuses:
            stmt = stmt.where(JobRow.status.in_([s.value for s in query.statuses]))
        if query.type is not None:
            stmt = stmt.where(JobRow.type == query.type.value)
        if query.created_after is not None:
            stmt = stmt.where(JobRow.created_at >= query.created_after)
        if query.created_before is not None:
            stmt = stmt.where(JobRow.created_at < query.created_before)
        if query.after is not None:
            stmt = stmt.where(
                tuple_(JobRow.created_at, JobRow.id) < tuple_(query.after.created_at, query.after.id)
            )
        stmt = stmt.order_by(JobRow.created_at.desc(), JobRow.id.desc()).limit(fetch)
        rows = (await self._session.execute(stmt)).scalars()
        return [_to_domain(row) for row in rows]

    async def lock_running_started_before(self, job_type: JobType, cutoff: datetime, limit: int) -> list[Job]:
        rows = (
            await self._session.execute(
                select(JobRow)
                .where(
                    JobRow.status == "running",
                    JobRow.type == job_type.value,
                    JobRow.started_at < cutoff,
                )
                .order_by(JobRow.started_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).scalars()
        return [_to_domain(row) for row in rows]


class SqlJobsUnitOfWork(SqlUnitOfWork):
    jobs: SqlJobRepository

    async def __aenter__(self) -> "SqlJobsUnitOfWork":
        await super().__aenter__()
        self.jobs = SqlJobRepository(self.session)
        return self

    async def commit(self) -> None:
        try:
            await super().commit()
        except IntegrityError as exc:
            if _violates_idempotency_index(exc):
                raise DuplicateIdempotencyKey from exc
            raise


def _violates_idempotency_index(exc: IntegrityError) -> bool:
    cause = getattr(exc.orig, "__cause__", None)
    name = getattr(cause, "constraint_name", None) or getattr(exc.orig, "constraint_name", None)
    if name is not None:
        return bool(name == IDEMPOTENCY_INDEX)
    return IDEMPOTENCY_INDEX in str(exc.orig)
