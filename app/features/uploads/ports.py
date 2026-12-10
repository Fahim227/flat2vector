from typing import Protocol

from app.features.uploads.domain import ImageKind, Upload
from app.shared.ports import UnitOfWork


class UploadRepository(Protocol):
    async def add(self, upload: Upload) -> None: ...

    async def get(self, upload_id: str) -> Upload | None: ...


class UploadsUnitOfWork(UnitOfWork, Protocol):
    @property
    def uploads(self) -> UploadRepository: ...


class ImageClassifier(Protocol):
    def classify(self, image: bytes) -> tuple[ImageKind, float]:
        """PHOTO or FLAT_SKETCH (never UNKNOWN) with a confidence in [0.5, 1.0]. Sync, CPU-bound."""
        ...
