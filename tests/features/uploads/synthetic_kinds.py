"""Deterministic synthetic image sets for the classifier tests (Pillow + random only)."""

import random
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageFilter

SIZE = (800, 600)


def _encode(im: Image.Image, index: int, *, jpeg_only: bool, quality: int) -> bytes:
    out = BytesIO()
    if jpeg_only or index % 2 == 0:
        im.convert("RGB").save(out, format="JPEG", quality=quality)
    else:
        im.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def _flat(rng: random.Random, index: int) -> bytes:
    paper = rng.randint(245, 255)
    im = Image.new("RGB", SIZE, (paper, paper, paper))
    draw = ImageDraw.Draw(im)
    if index % 3 == 0:  # light-grey filled region, sometimes with faint texture
        x0, y0 = rng.randint(100, 250), rng.randint(80, 200)
        box = (x0, y0, x0 + rng.randint(250, 400), y0 + rng.randint(200, 300))
        grey = rng.randint(215, 235)
        draw.rectangle(box, fill=(grey, grey, grey))
        if index % 2 == 0:
            noise = Image.effect_noise(SIZE, 12).convert("RGB")
            mask = Image.new("L", SIZE, 0)
            ImageDraw.Draw(mask).rectangle(box, fill=40)
            im = Image.composite(ImageChops.multiply(im, noise.point(lambda v: 200 + v // 5)), im, mask)
            draw = ImageDraw.Draw(im)
    for _ in range(rng.randint(5, 25)):
        ink = rng.randint(0, 60)
        colour = (ink, ink, ink)
        width = rng.randint(2, 5)
        kind = rng.choice(["line", "rect", "ellipse", "dash"])
        x0, y0 = rng.randint(20, 600), rng.randint(20, 400)
        x1, y1 = x0 + rng.randint(40, 180), y0 + rng.randint(40, 180)
        if kind == "line":
            pts = [(x0, y0), (x1, rng.randint(20, 580)), (rng.randint(20, 780), y1)]
            draw.line(pts, fill=colour, width=width)
        elif kind == "rect":
            draw.rectangle((x0, y0, x1, y1), outline=colour, width=width)
        elif kind == "ellipse":
            draw.ellipse((x0, y0, x1, y1), outline=colour, width=width)
        else:
            x = x0
            while x < x1 + 100:
                draw.line((x, y0, x + 8, y0), fill=colour, width=width)
                x += 16
    return _encode(im, index, jpeg_only=False, quality=85)


def _photo_background(rng: random.Random, index: int) -> Image.Image:
    style = index % 4
    if style == 0:  # colour gradient
        a = tuple(rng.randint(30, 220) for _ in range(3))
        b = tuple(rng.randint(30, 220) for _ in range(3))
        grad = Image.linear_gradient("L").resize(SIZE)
        return Image.composite(Image.new("RGB", SIZE, b), Image.new("RGB", SIZE, a), grad)
    if style == 1:  # mid-grey noisy wall
        base = Image.new("RGB", SIZE, (128, 128, 128))
        noise = Image.effect_noise(SIZE, 40).convert("RGB")
        return Image.blend(base, noise, 0.4)
    if style == 2:  # dark backdrop
        v = rng.randint(15, 45)
        base = Image.new("RGB", SIZE, (v, v, v + 5))
        return Image.blend(base, Image.effect_noise(SIZE, 20).convert("RGB"), 0.15)
    # near-white studio background with a soft shadow gradient
    v = rng.randint(238, 252)
    base = Image.new("RGB", SIZE, (v, v, v))
    shade = Image.linear_gradient("L").resize(SIZE).point(lambda p: 255 - p // 10)
    return ImageChops.multiply(base, Image.merge("RGB", (shade, shade, shade)))


def _photo(rng: random.Random, index: int) -> bytes:
    im = _photo_background(rng, index)
    colour = tuple(rng.choice([40, 90, 140, 200, 230]) for _ in range(3))
    colour = (colour[0], max(0, colour[1] - 40), colour[2]) if max(colour) - min(colour) < 60 else colour
    cx, cy = rng.randint(330, 470), rng.randint(250, 350)
    polygon = [
        (cx - 120, cy - 200),
        (cx + 120, cy - 200),
        (cx + 330, cy - 80),
        (cx + 230, cy + 20),
        (cx + 140, cy - 40),
        (cx + 150, cy + 240),
        (cx - 150, cy + 240),
        (cx - 140, cy - 40),
        (cx - 230, cy + 20),
        (cx - 330, cy - 80),
    ]
    garment = Image.new("RGB", SIZE, colour)
    texture = Image.effect_noise(SIZE, 50).convert("RGB")
    garment = Image.blend(garment, texture, 0.35)
    shading = Image.linear_gradient("L").resize(SIZE).filter(ImageFilter.GaussianBlur(20))
    garment = Image.composite(
        garment, ImageChops.multiply(garment, Image.new("RGB", SIZE, (150, 150, 150))), shading
    )
    mask = Image.new("L", SIZE, 0)
    ImageDraw.Draw(mask).polygon(polygon, fill=255)
    im.paste(garment, (0, 0), mask.filter(ImageFilter.GaussianBlur(1)))
    return _encode(im, index, jpeg_only=True, quality=90)


def flat_samples(n: int = 20, seed: int = 1) -> list[bytes]:
    rng = random.Random(seed)
    return [_flat(rng, i) for i in range(n)]


def photo_samples(n: int = 20, seed: int = 2) -> list[bytes]:
    rng = random.Random(seed)
    return [_photo(rng, i) for i in range(n)]
