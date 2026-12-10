import warnings
from collections.abc import Sequence
from dataclasses import dataclass, replace
from io import BytesIO
from typing import Protocol

from PIL import Image, UnidentifiedImageError

from app.features.uploads.domain import (
    MAX_PIXELS,
    MAX_SIDE,
    MAX_UPLOAD_BYTES,
    MIN_SIDE,
    FileTooLarge,
    InvalidImage,
    UnsupportedMediaType,
)

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# MPO is not a registered opener: the JPEG opener returns an MPO file object for MPO data
# (format == "MPO"), so only JPEG and PNG are listed here and MPO is checked via ``format``.
_OPEN_FORMATS = ["JPEG", "PNG"]


@dataclass(frozen=True)
class ImageInfo:
    size_bytes: int
    content_type: str | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class ValidImage:
    content_type: str
    width: int
    height: int
    size_bytes: int


class Validator(Protocol):
    def validate(self, data: bytes, info: ImageInfo) -> ImageInfo: ...


def _too_many_pixels(width: int, height: int) -> InvalidImage:
    return InvalidImage(f"The image has more than 40 megapixels (got {width}x{height}).")


class MaxBytes:
    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes

    def validate(self, data: bytes, info: ImageInfo) -> ImageInfo:
        if len(data) > self._max_bytes:
            raise FileTooLarge("The file is larger than 20 MB.")
        return info


class MagicBytes:
    def validate(self, data: bytes, info: ImageInfo) -> ImageInfo:
        if data == b"":
            raise InvalidImage("The file is empty.")
        if data.startswith(_JPEG_MAGIC):
            return replace(info, content_type="image/jpeg")
        if data.startswith(_PNG_MAGIC):
            return replace(info, content_type="image/png")
        raise UnsupportedMediaType("Only JPG and PNG images are supported.")


class Decodes:
    def __init__(self, max_pixels: int) -> None:
        self._max_pixels = max_pixels

    def validate(self, data: bytes, info: ImageInfo) -> ImageInfo:
        if info.content_type is None:
            raise ValueError("Decodes needs content_type from MagicBytes")
        allowed = {"JPEG", "MPO"} if info.content_type == "image/jpeg" else {"PNG"}
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with warnings.catch_warnings():
                    # Pillow warns from ``open`` above 89M pixels, before the header is readable
                    # here. Our own limit below is stricter, so ignore the warning for this probe.
                    warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                    try:
                        probe = Image.open(BytesIO(data), formats=_OPEN_FORMATS)
                    except Image.DecompressionBombError as exc:  # >178M pixels: size not available
                        raise InvalidImage("The image has more than 40 megapixels.") from exc
                with probe:
                    if probe.format not in allowed:
                        raise InvalidImage("The image could not be decoded.")
                    width, height = probe.size  # header only: no pixel decode yet
                    if width * height > self._max_pixels:
                        raise _too_many_pixels(width, height)
                    probe.verify()
                with Image.open(BytesIO(data), formats=_OPEN_FORMATS) as im:
                    im.load()  # full decode: catches truncated files
                    width, height = im.size
        except InvalidImage:
            raise
        except (
            UnidentifiedImageError,
            OSError,
            SyntaxError,
            ValueError,
            EOFError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as exc:
            raise InvalidImage("The image could not be decoded.") from exc
        return replace(info, width=width, height=height)


class Dimensions:
    def __init__(self, min_side: int, max_side: int) -> None:
        self._min_side = min_side
        self._max_side = max_side

    def validate(self, data: bytes, info: ImageInfo) -> ImageInfo:
        if info.width is None or info.height is None:
            raise ValueError("Dimensions needs width and height from Decodes")
        for side in (info.width, info.height):
            if not self._min_side <= side <= self._max_side:
                raise InvalidImage(
                    f"The image must be between {self._min_side} and {self._max_side} pixels "
                    f"on each side (got {info.width}x{info.height})."
                )
        return info


class MaxPixels:
    def __init__(self, max_pixels: int) -> None:
        self._max_pixels = max_pixels

    def validate(self, data: bytes, info: ImageInfo) -> ImageInfo:
        if info.width is None or info.height is None:
            raise ValueError("MaxPixels needs width and height from Decodes")
        if info.width * info.height > self._max_pixels:
            raise _too_many_pixels(info.width, info.height)
        return info


def default_validators() -> list[Validator]:
    return [
        MaxBytes(MAX_UPLOAD_BYTES),
        MagicBytes(),
        Decodes(MAX_PIXELS),
        Dimensions(MIN_SIDE, MAX_SIDE),
        MaxPixels(MAX_PIXELS),
    ]


def run_validators(validators: Sequence[Validator], data: bytes) -> ValidImage:
    info = ImageInfo(size_bytes=len(data))
    for validator in validators:
        info = validator.validate(data, info)
    if info.content_type is None or info.width is None or info.height is None:
        raise ValueError("validator chain incomplete")
    return ValidImage(
        content_type=info.content_type, width=info.width, height=info.height, size_bytes=info.size_bytes
    )
