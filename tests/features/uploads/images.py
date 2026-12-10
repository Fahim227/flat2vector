"""Pillow-built test images. Not tests themselves."""

import struct
import zlib
from io import BytesIO
from typing import Any

from PIL import Image, ImageDraw, TiffImagePlugin

COMMENT_TEXT = b"secret-comment-text"
XMP_MARKER = b"http://ns.adobe.com/xap/1.0/"


def make_image(
    fmt: str,
    size: tuple[int, int] = (400, 300),
    mode: str = "RGB",
    color: Any = (200, 60, 60),
    **save_kwargs: Any,
) -> bytes:
    im = Image.new(mode, size, color)
    if min(size) >= 40:
        ImageDraw.Draw(im).rectangle((10, 10, size[0] // 2, size[1] // 2), fill=color)
    out = BytesIO()
    im.save(out, format=fmt, **save_kwargs)
    return out.getvalue()


def _app_segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def jpeg_with_exif(
    orientation: int | None = None,
    gps: bool = True,
    xmp: bool = True,
    comment: bool = True,
    size: tuple[int, int] = (400, 300),
) -> bytes:
    """JPEG with EXIF (optional orientation, GPS), an XMP APP1 segment and a COM segment."""
    im = Image.new("RGB", size, (30, 120, 200))
    ImageDraw.Draw(im).rectangle((20, 20, size[0] // 2, size[1] // 2), fill=(250, 250, 250))
    exif = Image.Exif()
    exif[0x010F] = "SecretMake"  # Make
    if orientation is not None:
        exif[0x0112] = orientation
    if gps:
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1] = "N"
        gps_ifd[2] = (TiffImagePlugin.IFDRational(40, 1),) * 3
        gps_ifd[3] = "E"
        gps_ifd[4] = (TiffImagePlugin.IFDRational(70, 1),) * 3
    out = BytesIO()
    im.save(out, format="JPEG", quality=90, exif=exif)
    data = out.getvalue()
    extra = b""
    if xmp:
        extra += _app_segment(0xE1, XMP_MARKER + b"\x00<x:xmpmeta>secret</x:xmpmeta>")
    if comment:
        extra += _app_segment(0xFE, COMMENT_TEXT)
    return data[:2] + extra + data[2:]


def png_with_header_size(width: int, height: int) -> bytes:
    """A real 1x1 PNG whose IHDR claims width x height (CRC recomputed)."""
    real = make_image("PNG", size=(1, 1))
    assert real[12:16] == b"IHDR"
    ihdr = struct.pack(">II", width, height) + real[24:29]
    crc = struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    return real[:16] + ihdr + crc + real[33:]


def gradient_16bit_png(size: tuple[int, int] = (512, 256)) -> bytes:
    w, h = size
    im = Image.new("I;16", size)
    im.putdata([int(x * 65535 / (w - 1)) for _ in range(h) for x in range(w)])
    out = BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def padded_png(total_size: int) -> bytes:
    base = make_image("PNG", size=(300, 300))
    assert len(base) <= total_size
    return base + b"\x00" * (total_size - len(base))


def truncated_jpeg() -> bytes:
    data = make_image("JPEG", size=(600, 600), quality=90)
    # a noisy image so the file is big enough to cut meaningfully
    noisy = Image.effect_noise((600, 600), 80).convert("RGB")
    out = BytesIO()
    noisy.save(out, format="JPEG", quality=90)
    data = out.getvalue()
    return data[: len(data) // 2]


def mpo_bytes(size: tuple[int, int] = (400, 300)) -> bytes:
    first = Image.new("RGB", size, (10, 200, 10))
    second = Image.new("RGB", size, (200, 10, 10))
    out = BytesIO()
    first.save(out, format="MPO", save_all=True, append_images=[second])
    return out.getvalue()
