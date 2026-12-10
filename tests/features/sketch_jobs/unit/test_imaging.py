from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from app.features.sketch_jobs import imaging
from app.features.sketch_jobs.imaging import InvalidSketchImage, normalise_sketch, prepare_photo


def _png(img: Image.Image) -> bytes:
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _open(data: bytes) -> Image.Image:
    return Image.open(BytesIO(data))


def test_normalise_outputs_a_1024_rgb_png() -> None:
    img = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(img).rectangle((50, 50, 350, 250), outline="black", width=4)
    result = normalise_sketch(_png(img))
    out = _open(result.png)
    assert (out.format, out.mode, out.size) == ("PNG", "RGB", (1024, 1024))
    assert (result.width, result.height) == (1024, 1024)


def test_normalise_flattens_transparency_onto_white() -> None:
    img = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(img).rectangle((50, 50, 150, 150), outline=(0, 0, 0, 255), width=5)
    out = _open(normalise_sketch(_png(img)).png)
    for corner in ((0, 0), (1023, 0), (0, 1023), (1023, 1023)):
        assert out.getpixel(corner) == (255, 255, 255)


def test_normalise_trims_centres_and_scales_the_content() -> None:
    img = Image.new("RGB", (2000, 2000), "white")
    ImageDraw.Draw(img).rectangle((300, 900, 599, 999), outline="black", width=6)  # 300 x 100
    out = _open(normalise_sketch(_png(img)).png).convert("L")
    bbox = out.point(lambda v: 255 if v < 245 else 0).getbbox()
    assert bbox is not None
    left, top, right, bottom = bbox
    assert abs((right - left) - 896) <= 2
    assert abs((left + right) / 2 - 512) <= 2
    assert abs((top + bottom) / 2 - 512) <= 2


def test_normalise_upscales_small_input() -> None:
    img = Image.new("RGB", (10, 10), "white")
    ImageDraw.Draw(img).rectangle((1, 1, 8, 8), outline="black")
    out = _open(normalise_sketch(_png(img)).png).convert("L")
    bbox = out.point(lambda v: 255 if v < 245 else 0).getbbox()
    assert bbox is not None
    assert bbox[2] - bbox[0] >= 890


@pytest.mark.parametrize("mode", ["L", "P", "1", "LA"])
def test_normalise_accepts_other_modes(mode: str) -> None:
    base = Image.new("RGB", (100, 80), "white")
    ImageDraw.Draw(base).line((10, 10, 90, 70), fill="black", width=3)
    img = base.convert(mode)
    assert normalise_sketch(_png(img)).width == 1024


def test_normalise_rejects_blank_garbage_and_huge() -> None:
    with pytest.raises(InvalidSketchImage, match="blank"):
        normalise_sketch(_png(Image.new("RGB", (50, 50), "white")))
    with pytest.raises(InvalidSketchImage, match="unreadable"):
        normalise_sketch(b"not an image")


def test_normalise_rejects_too_many_pixels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imaging, "MAX_SKETCH_PIXELS", 100)
    with pytest.raises(InvalidSketchImage):
        normalise_sketch(_png(Image.new("RGB", (20, 20), "black")))


def test_prepare_photo_downscales_flattens_and_makes_a_jpeg() -> None:
    img = Image.new("RGBA", (3000, 1000), (0, 0, 0, 0))
    data = prepare_photo(_png(img))
    assert data[:2] == b"\xff\xd8"
    out = _open(data)
    assert out.size == (2048, 683)
    px = out.convert("RGB").getpixel((10, 10))
    assert min(px) >= 250


def test_prepare_photo_never_upscales() -> None:
    assert _open(prepare_photo(_png(Image.new("RGB", (800, 600), "red")))).size == (800, 600)


def test_prepare_photo_rejects_garbage() -> None:
    with pytest.raises(InvalidSketchImage):
        prepare_photo(b"garbage")
