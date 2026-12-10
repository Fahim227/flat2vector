from datetime import datetime

from sqlalchemy import REAL, DateTime, Integer, Text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.features.uploads.domain import DeclaredKind, ImageKind, Upload
from app.shared.db.base import Base
from app.shared.db.uow import SqlUnitOfWork


class UploadRow(Base):
    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    storage_key: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    declared_kind: Mapped[str] = mapped_column(Text)
    detected_kind: Mapped[str] = mapped_column(Text)
    kind_confidence: Mapped[float] = mapped_column(REAL)
    sha256: Mapped[str] = mapped_column(Text)
    client_ip_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


def _to_row(upload: Upload) -> UploadRow:
    return UploadRow(
        id=upload.id,
        storage_key=upload.storage_key,
        filename=upload.filename,
        content_type=upload.content_type,
        size_bytes=upload.size_bytes,
        width=upload.width,
        height=upload.height,
        declared_kind=upload.declared_kind.value,
        detected_kind=upload.detected_kind.value,
        kind_confidence=upload.kind_confidence,
        sha256=upload.sha256,
        client_ip_hash=upload.client_ip_hash,
        created_at=upload.created_at,
        expires_at=upload.expires_at,
    )


def _to_domain(row: UploadRow) -> Upload:
    return Upload(
        id=row.id,
        storage_key=row.storage_key,
        filename=row.filename,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        width=row.width,
        height=row.height,
        declared_kind=DeclaredKind(row.declared_kind),
        detected_kind=ImageKind(row.detected_kind),
        kind_confidence=row.kind_confidence,
        sha256=row.sha256,
        client_ip_hash=row.client_ip_hash,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


class SqlUploadRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, upload: Upload) -> None:
        self._session.add(_to_row(upload))

    async def get(self, upload_id: str) -> Upload | None:
        row = await self._session.get(UploadRow, upload_id)
        return _to_domain(row) if row is not None else None


class SqlUploadsUnitOfWork(SqlUnitOfWork):
    uploads: SqlUploadRepository

    async def __aenter__(self) -> "SqlUploadsUnitOfWork":
        await super().__aenter__()
        self.uploads = SqlUploadRepository(self.session)
        return self
