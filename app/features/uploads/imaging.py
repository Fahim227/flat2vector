from dataclasses import dataclass
from io import BytesIO
from typing import Any

from PIL import Image, ImageOps

from app.features.uploads.validation import ValidImage

PREVIEW_MAX_SIDE = 512
_ALPHA_MODES = {"RGBA", "LA", "PA"}
_HIGH_DEPTH_MODES = {"I;16", "I;16B", "I;16L", "I"}


@dataclass(frozen=True)
class ProcessedImage:
    clean: bytes
    preview: bytes
    width: int
    height: int  # width/height are after EXIF orientation


def _normalise(img: Image.Image) -> Image.Image:
    if img.mode in _ALPHA_MODES or "transparency" in img.info:
        rgba = img.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(canvas, rgba).convert("RGB")
    if img.mode in _HIGH_DEPTH_MODES:
        return img.convert("I").point(lambda v: v / 256).convert("L")
    if img.mode == "L":
        return img
    if img.mode == "1":
        return img.convert("L")
    return img.convert("RGB")


def strip_and_preview(data: bytes, image: ValidImage) -> ProcessedImage:
    """Re-encode without metadata (ICC profile kept) and make a WebP preview."""
    with Image.open(BytesIO(data)) as opened:
        icc = opened.info.get("icc_profile")
        oriented = ImageOps.exif_transpose(opened)
        img = _normalise(oriented)
    img.info = {}

    save_args: dict[str, Any] = (
        {"format": "JPEG", "quality": 92} if image.content_type == "image/jpeg" else {"format": "PNG"}
    )
    if icc:
        save_args["icc_profile"] = icc
    clean = BytesIO()
    img.save(clean, **save_args)

    preview_img = img.copy()
    preview_img.thumbnail((PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS)
    preview = BytesIO()
    preview_img.convert("RGB").save(preview, format="WEBP", quality=80)

    return ProcessedImage(
        clean=clean.getvalue(), preview=preview.getvalue(), width=img.width, height=img.height
    )
