from io import BytesIO

import pytest
from PIL import Image, ImageCms

from app.features.uploads.imaging import strip_and_preview
from app.features.uploads.validation import ValidImage
from tests.features.uploads.images import (
    COMMENT_TEXT,
    XMP_MARKER,
    gradient_16bit_png,
    jpeg_with_exif,
    make_image,
)


def _valid(data: bytes, content_type: str) -> ValidImage:
    with Image.open(BytesIO(data)) as im:
        return ValidImage(content_type, im.width, im.height, len(data))


def _jpeg(data: bytes) -> object:
    return strip_and_preview(data, _valid(data, "image/jpeg"))


def _open(data: bytes) -> Image.Image:
    im = Image.open(BytesIO(data))
    im.load()
    return im


def test_exif_gps_xmp_comment_are_stripped() -> None:
    original = jpeg_with_exif(orientation=None)
    assert b"Exif" in original
    assert XMP_MARKER in original
    assert COMMENT_TEXT in original
    result = strip_and_preview(original, _valid(original, "image/jpeg"))
    assert b"Exif" not in result.clean
    assert b"http://ns.adobe.com/xap" not in result.clean
    assert COMMENT_TEXT not in result.clean
    assert b"SecretMake" not in result.clean
    with Image.open(BytesIO(result.clean)) as im:
        assert len(im.getexif()) == 0
        assert not im.info.get("comment")


def test_orientation_is_applied_and_dimensions_swapped() -> None:
    original = jpeg_with_exif(orientation=6, size=(400, 300))
    result = strip_and_preview(original, _valid(original, "image/jpeg"))
    assert (result.width, result.height) == (300, 400)
    im = _open(result.clean)
    assert im.size == (300, 400)
    assert 0x0112 not in im.getexif()


def test_cmyk_jpeg_becomes_rgb_jpeg() -> None:
    original = make_image("JPEG", mode="CMYK", color=(0, 100, 100, 0))
    result = strip_and_preview(original, _valid(original, "image/jpeg"))
    im = _open(result.clean)
    assert im.format == "JPEG"
    assert im.mode == "RGB"


def test_rgba_png_is_flattened_onto_white() -> None:
    im = Image.new("RGBA", (300, 300), (255, 0, 0, 0))
    im.putpixel((5, 5), (0, 0, 255, 255))
    out = BytesIO()
    im.save(out, format="PNG")
    original = out.getvalue()
    result = strip_and_preview(original, _valid(original, "image/png"))
    clean = _open(result.clean)
    assert clean.format == "PNG"
    assert clean.mode == "RGB"
    assert clean.getpixel((100, 100)) == (255, 255, 255)
    assert clean.getpixel((5, 5)) == (0, 0, 255)


def test_palette_png_with_transparency_is_flattened_onto_white() -> None:
    im = Image.new("P", (300, 300), 0)
    im.putpalette([255, 0, 0, 0, 255, 0] + [0] * 250 * 3)
    im.putpixel((5, 5), 1)
    out = BytesIO()
    im.save(out, format="PNG", transparency=0)
    original = out.getvalue()
    assert "transparency" in Image.open(BytesIO(original)).info
    result = strip_and_preview(original, _valid(original, "image/png"))
    clean = _open(result.clean)
    assert clean.mode == "RGB"
    assert clean.getpixel((100, 100)) == (255, 255, 255)
    assert clean.getpixel((5, 5)) == (0, 255, 0)


def test_16bit_greyscale_is_scaled_to_8bit() -> None:
    original = gradient_16bit_png(size=(512, 256))
    assert Image.open(BytesIO(original)).mode.startswith("I")
    result = strip_and_preview(original, _valid(original, "image/png"))
    clean = _open(result.clean)
    assert clean.mode == "L"
    assert abs(clean.getpixel((256, 10)) - 128) <= 2  # type: ignore[operator]
    assert clean.getpixel((0, 10)) == 0
    assert clean.getpixel((511, 10)) == 255


def test_grey_jpeg_stays_decodable() -> None:
    original = make_image("JPEG", mode="L", color=120)
    result = strip_and_preview(original, _valid(original, "image/jpeg"))
    clean = _open(result.clean)
    assert clean.format == "JPEG"
    assert clean.mode == "L"


def test_bilevel_png_becomes_grey() -> None:
    original = make_image("PNG", mode="1", color=1)
    result = strip_and_preview(original, _valid(original, "image/png"))
    assert _open(result.clean).mode == "L"


def test_png_in_png_out() -> None:
    original = make_image("PNG")
    result = strip_and_preview(original, _valid(original, "image/png"))
    assert _open(result.clean).format == "PNG"


@pytest.mark.parametrize("size", [(1200, 800), (800, 1200)])
def test_preview_is_webp_with_longest_side_512(size: tuple[int, int]) -> None:
    original = make_image("JPEG", size=size)
    result = strip_and_preview(original, _valid(original, "image/jpeg"))
    assert result.preview[:4] == b"RIFF"
    assert result.preview[8:12] == b"WEBP"
    preview = _open(result.preview)
    assert max(preview.size) == 512


def test_preview_is_not_upscaled() -> None:
    original = make_image("PNG", size=(300, 260))
    result = strip_and_preview(original, _valid(original, "image/png"))
    assert _open(result.preview).size == (300, 260)


def test_icc_profile_is_kept() -> None:
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    original = make_image("JPEG", icc_profile=icc)
    result = strip_and_preview(original, _valid(original, "image/jpeg"))
    assert _open(result.clean).info.get("icc_profile") == icc
