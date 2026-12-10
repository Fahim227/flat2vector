from io import BytesIO

from PIL import Image

from app.features.sketch_jobs.adapters.fake import FakeSketchGenerator, render_fake_sketch
from app.features.sketch_jobs.domain import ALL_STYLES, SketchStyle
from app.features.sketch_jobs.imaging import normalise_sketch


def test_each_style_is_a_deterministic_1024_png() -> None:
    for style in ALL_STYLES:
        data = render_fake_sketch(style)
        img = Image.open(BytesIO(data))
        assert (img.format, img.size) == ("PNG", (1024, 1024))
        assert render_fake_sketch(style) == data


def test_styles_differ() -> None:
    assert len({render_fake_sketch(s) for s in ALL_STYLES}) == 3


def test_normalise_accepts_every_fake() -> None:
    for style in ALL_STYLES:
        assert normalise_sketch(render_fake_sketch(style)).width == 1024


async def test_generate_records_calls_without_the_prompt() -> None:
    gen = FakeSketchGenerator()
    out = await gen.generate(b"img", "image/jpeg", SketchStyle.BOLD, "secret prompt")
    assert out == render_fake_sketch(SketchStyle.BOLD)
    assert gen.calls == [("image/jpeg", SketchStyle.BOLD)]
