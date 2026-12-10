from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps

from app.features.sketch_jobs.domain import SKETCH_SIZE

PHOTO_MAX_SIDE = 2048
SKETCH_PADDING = 64  # each side at 1024 px; content box 896 px
MAX_SKETCH_PIXELS = 40_000_000
WHITE_THRESHOLD = 245  # grey >= this counts as background when trimming


class InvalidSketchImage(ValueError):
    pass


@dataclass(frozen=True)
class NormalisedSketch:
    png: bytes
    width: int
    height: int


def _flatten_to_rgb(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        return Image.alpha_composite(canvas, rgba).convert("RGB")
    return img.convert("RGB")


def prepare_photo(data: bytes, max_side: int = PHOTO_MAX_SIDE) -> bytes:
    """Downscale to ``max_side`` (never upscale), flatten alpha onto white, re-encode as JPEG q90."""
    try:
        with Image.open(BytesIO(data)) as opened:
            oriented = ImageOps.exif_transpose(opened)
            img = _flatten_to_rgb(oriented)
    except Exception as exc:
        raise InvalidSketchImage("unreadable image") from exc
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    out = BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


def normalise_sketch(data: bytes, size: int = SKETCH_SIZE, padding: int = SKETCH_PADDING) -> NormalisedSketch:
    """Trim the white margin, scale to fit, centre on a white ``size`` x ``size`` canvas, encode as PNG."""
    try:
        with Image.open(BytesIO(data)) as opened:
            if opened.width * opened.height > MAX_SKETCH_PIXELS:
                raise InvalidSketchImage("image too large")
            img = _flatten_to_rgb(opened)
    except InvalidSketchImage:
        raise
    except Exception as exc:
        raise InvalidSketchImage("unreadable image") from exc
    ink = img.convert("L").point(lambda v: 255 if v < WHITE_THRESHOLD else 0)
    bbox = ink.getbbox()
    if bbox is None:
        raise InvalidSketchImage("blank image")
    content = img.crop(bbox)
    box = size - 2 * padding
    scale = box / max(content.size)
    new_size = (max(1, round(content.width * scale)), max(1, round(content.height * scale)))
    content = content.resize(new_size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), (255, 255, 255))
    canvas.paste(content, ((size - new_size[0]) // 2, (size - new_size[1]) // 2))
    out = BytesIO()
    canvas.save(out, format="PNG")
    return NormalisedSketch(png=out.getvalue(), width=size, height=size)
