import pytest

from app.features.uploads.domain import (
    MAX_PIXELS,
    MAX_UPLOAD_BYTES,
    FileTooLarge,
    InvalidImage,
    UnsupportedMediaType,
)
from app.features.uploads.validation import (
    Decodes,
    Dimensions,
    ImageInfo,
    MagicBytes,
    MaxBytes,
    MaxPixels,
    default_validators,
    run_validators,
)
from tests.features.uploads.images import (
    make_image,
    mpo_bytes,
    png_with_header_size,
    truncated_jpeg,
)

JPEG = make_image("JPEG", size=(400, 300))
PNG = make_image("PNG", size=(400, 300))


class TestMaxBytes:
    def test_at_limit_passes(self) -> None:
        info = ImageInfo(size_bytes=10)
        assert MaxBytes(10).validate(b"x" * 10, info) is info

    def test_over_limit_raises(self) -> None:
        with pytest.raises(FileTooLarge, match="20 MB"):
            MaxBytes(10).validate(b"x" * 11, ImageInfo(size_bytes=11))


class TestMagicBytes:
    def test_jpeg(self) -> None:
        assert MagicBytes().validate(JPEG, ImageInfo(len(JPEG))).content_type == "image/jpeg"

    def test_png(self) -> None:
        assert MagicBytes().validate(PNG, ImageInfo(len(PNG))).content_type == "image/png"

    def test_empty_is_invalid_image(self) -> None:
        with pytest.raises(InvalidImage, match=r"The file is empty\."):
            MagicBytes().validate(b"", ImageInfo(0))

    @pytest.mark.parametrize(
        "data",
        [
            b"hello world",
            b"GIF89a....",
            b"RIFF\x00\x00\x00\x00WEBPVP8 ",
            b"BM\x00\x00",
            b"\x00\x00\x00\x18ftypheic",
        ],
    )
    def test_other_formats_are_unsupported(self, data: bytes) -> None:
        with pytest.raises(UnsupportedMediaType, match="Only JPG and PNG"):
            MagicBytes().validate(data, ImageInfo(len(data)))


class TestDecodes:
    def _run(self, data: bytes, content_type: str, max_pixels: int = MAX_PIXELS) -> ImageInfo:
        return Decodes(max_pixels).validate(data, ImageInfo(len(data), content_type))

    def test_valid_jpeg_and_png_set_dimensions(self) -> None:
        info = self._run(JPEG, "image/jpeg")
        assert (info.width, info.height) == (400, 300)
        info = self._run(PNG, "image/png")
        assert (info.width, info.height) == (400, 300)

    def test_mpo_is_accepted_as_jpeg(self) -> None:
        info = self._run(mpo_bytes(), "image/jpeg")
        assert (info.width, info.height) == (400, 300)

    def test_garbage_after_jpeg_magic(self) -> None:
        with pytest.raises(InvalidImage, match="could not be decoded"):
            self._run(b"\xff\xd8\xff" + b"garbage" * 50, "image/jpeg")

    def test_truncated_jpeg(self) -> None:
        with pytest.raises(InvalidImage, match="could not be decoded"):
            self._run(truncated_jpeg(), "image/jpeg")

    def test_png_bytes_claimed_as_jpeg_mismatch(self) -> None:
        with pytest.raises(InvalidImage):
            self._run(PNG, "image/jpeg")

    def test_header_bomb_is_rejected_before_pixel_decode(self) -> None:
        data = png_with_header_size(10000, 10000)
        assert len(data) < 200
        with pytest.raises(InvalidImage, match=r"more than 40 megapixels.*10000x10000"):
            self._run(data, "image/png")

    def test_extreme_header_bomb_is_rejected(self) -> None:
        with pytest.raises(InvalidImage, match=r"more than 40 megapixels"):
            self._run(png_with_header_size(20000, 20000), "image/png")

    def test_requires_content_type(self) -> None:
        with pytest.raises(ValueError, match="content_type"):
            Decodes(MAX_PIXELS).validate(JPEG, ImageInfo(len(JPEG)))


class TestDimensions:
    @pytest.mark.parametrize("size", [(256, 256), (8000, 300), (300, 8000)])
    def test_accepts(self, size: tuple[int, int]) -> None:
        info = ImageInfo(1, "image/png", *size)
        assert Dimensions(256, 8000).validate(b"", info) is info

    @pytest.mark.parametrize("size", [(255, 300), (300, 255), (300, 8001), (8001, 300)])
    def test_rejects(self, size: tuple[int, int]) -> None:
        with pytest.raises(InvalidImage, match="between 256 and 8000 pixels"):
            Dimensions(256, 8000).validate(b"", ImageInfo(1, "image/png", *size))

    def test_needs_dimensions(self) -> None:
        with pytest.raises(ValueError):
            Dimensions(256, 8000).validate(b"", ImageInfo(1, "image/png"))


class TestMaxPixels:
    def test_at_limit_passes(self) -> None:
        info = ImageInfo(1, "image/png", 8000, 5000)
        assert MaxPixels(MAX_PIXELS).validate(b"", info) is info

    def test_over_limit_raises(self) -> None:
        with pytest.raises(InvalidImage, match="more than 40 megapixels"):
            MaxPixels(MAX_PIXELS).validate(b"", ImageInfo(1, "image/png", 8000, 5001))

    def test_needs_dimensions(self) -> None:
        with pytest.raises(ValueError):
            MaxPixels(MAX_PIXELS).validate(b"", ImageInfo(1, "image/png"))


class TestRunValidators:
    def test_default_chain_jpeg(self) -> None:
        v = run_validators(default_validators(), JPEG)
        assert (v.content_type, v.width, v.height, v.size_bytes) == ("image/jpeg", 400, 300, len(JPEG))

    def test_default_chain_png(self) -> None:
        v = run_validators(default_validators(), PNG)
        assert (v.content_type, v.width, v.height) == ("image/png", 400, 300)

    def test_stops_at_first_failure(self) -> None:
        with pytest.raises(FileTooLarge):
            run_validators(default_validators(), b"a" * (21 * 1024 * 1024))

    def test_text_is_unsupported(self) -> None:
        with pytest.raises(UnsupportedMediaType):
            run_validators(default_validators(), b"just text")

    def test_exact_max_bytes_passes_size_check(self) -> None:
        assert MaxBytes(MAX_UPLOAD_BYTES).validate(b"x" * MAX_UPLOAD_BYTES, ImageInfo(1)) is not None

    def test_too_small_image(self) -> None:
        with pytest.raises(InvalidImage):
            run_validators(default_validators(), make_image("PNG", size=(255, 300)))

    def test_incomplete_chain(self) -> None:
        with pytest.raises(ValueError, match="validator chain incomplete"):
            run_validators([MaxBytes(10)], b"x")
