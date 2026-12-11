import asyncio
import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from app.features.uploads.domain import (
    PREVIEW_CONTENT_TYPE,
    UPLOAD_ID_RE,
    DeclaredKind,
    ImageKind,
    Upload,
)
from app.features.uploads.imaging import ProcessedImage, strip_and_preview
from app.features.uploads.ports import ImageClassifier, UploadsUnitOfWork
from app.features.uploads.validation import Validator, ValidImage, run_validators
from app.shared.errors import NotFound
from app.shared.limits.policy import Bucket, enforce
from app.shared.ports import Clock, IdFactory, ObjectStorage, RateLimiter, UrlSigner


@dataclass(frozen=True)
class UploadView:
    upload: Upload
    preview_url: str


@dataclass(frozen=True)
class _Prepared:
    valid: ValidImage
    processed: ProcessedImage
    kind: ImageKind
    confidence: float
    sha256: str


class UploadService:
    def __init__(
        self,
        uow: Callable[[], UploadsUnitOfWork],
        storage: ObjectStorage,
        signer: UrlSigner,
        classifier: ImageClassifier,
        validators: Sequence[Validator],
        ids: IdFactory,
        clock: Clock,
        ttl: timedelta,
        limiter: RateLimiter,
    ) -> None:
        self._uow = uow
        self._storage = storage
        self._signer = signer
        self._classifier = classifier
        self._validators = validators
        self._ids = ids
        self._clock = clock
        self._ttl = ttl
        self._limiter = limiter

    def _prepare(self, data: bytes) -> _Prepared:
        valid = run_validators(self._validators, data)
        processed = strip_and_preview(data, valid)
        kind, confidence = self._classifier.classify(processed.clean)
        return _Prepared(valid, processed, kind, confidence, hashlib.sha256(data).hexdigest())

    async def create(
        self, data: bytes, filename: str | None, declared_kind: DeclaredKind, ip_hash: str
    ) -> UploadView:
        await enforce(self._limiter, Bucket.UPLOADS, ip_hash)
        prepared = await asyncio.to_thread(self._prepare, data)
        upload = Upload.new(
            id=self._ids.new("upl"),
            filename=filename,
            content_type=prepared.valid.content_type,
            size_bytes=len(data),
            width=prepared.processed.width,
            height=prepared.processed.height,
            declared_kind=declared_kind,
            kind=prepared.kind,
            confidence=prepared.confidence,
            sha256=prepared.sha256,
            client_ip_hash=ip_hash,
            now=self._clock.now(),
            ttl=self._ttl,
        )
        await self._storage.put(upload.storage_key, prepared.processed.clean, upload.content_type)
        await self._storage.put(upload.preview_key, prepared.processed.preview, PREVIEW_CONTENT_TYPE)
        async with self._uow() as uow:
            await uow.uploads.add(upload)
            await uow.commit()
        return UploadView(upload, self._signer.signed_url(upload.preview_key))

    async def get(self, upload_id: str) -> UploadView:
        if not UPLOAD_ID_RE.fullmatch(upload_id):
            raise NotFound("Upload not found")
        async with self._uow() as uow:
            upload = await uow.uploads.get(upload_id)
        if upload is None or upload.is_expired(self._clock.now()):
            raise NotFound("Upload not found")
        return UploadView(upload, self._signer.signed_url(upload.preview_key))
