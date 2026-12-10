from collections.abc import Mapping
from io import BytesIO

from PIL import Image, ImageDraw

from app.features.sketch_jobs.domain import SketchStyle

FAKE_LINE_WIDTH: Mapping[SketchStyle, int] = {
    SketchStyle.TECHNICAL: 3,
    SketchStyle.CLEAN: 5,
    SketchStyle.BOLD: 9,
}

_SIZE = 1024


def render_fake_sketch(style: SketchStyle) -> bytes:
    """A deterministic 1024 px T-shirt outline on white; the line weight depends on the style."""
    width = FAKE_LINE_WIDTH[style]
    img = Image.new("RGB", (_SIZE, _SIZE), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    outline = [
        (380, 180),  # left neck
        (190, 260),  # left shoulder tip
        (80, 470),  # left sleeve end (outer)
        (210, 530),  # left sleeve end (inner)
        (280, 430),  # left armpit
        (280, 860),  # left hem
        (744, 860),  # right hem
        (744, 430),  # right armpit
        (814, 530),  # right sleeve end (inner)
        (944, 470),  # right sleeve end (outer)
        (834, 260),  # right shoulder tip
        (644, 180),  # right neck
    ]
    draw.line([*outline, outline[0]], fill=(0, 0, 0), width=width, joint="curve")
    draw.arc((380, 100, 644, 330), start=0, end=180, fill=(0, 0, 0), width=width)  # neckline
    draw.line([(512, 230), (512, 520)], fill=(0, 0, 0), width=width)  # placket
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


class FakeSketchGenerator:
    """Used when no Gemini key is set (dev, compose, tests). Never raises, never calls the network."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, SketchStyle]] = []

    async def generate(self, image: bytes, mime_type: str, style: SketchStyle, prompt: str) -> bytes:
        self.calls.append((mime_type, style))
        return render_fake_sketch(style)
