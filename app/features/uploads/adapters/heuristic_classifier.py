import math
from io import BytesIO

from PIL import Image, ImageStat

from app.features.uploads.domain import ImageKind

# The weights and WHITE_LEVEL are the starting values from the spec; they were checked (not
# retuned) against the deterministic synthetic set in tests/features/uploads/synthetic_kinds.py
# and the two real flat sketches in tests/fixtures/kinds/flat/. No real garment photos were
# available. The output is information only: it never changes the user's declared kind.
WHITE_LEVEL = 215
BIAS = -2.0
W_WHITE = 8.0
W_SAT = -10.0
W_MID = -6.0
W_DARK = 2.0

_ANALYSIS_SIDE = 512


class HeuristicImageClassifier:
    """Colour-histogram heuristic: flat sketches are mostly white paper with few mid-tones."""

    def classify(self, image: bytes) -> tuple[ImageKind, float]:
        with Image.open(BytesIO(image)) as opened:
            if opened.format == "JPEG":
                opened.draft("RGB", (_ANALYSIS_SIDE, _ANALYSIS_SIDE))
            rgb = opened.convert("RGB")
        rgb.thumbnail((_ANALYSIS_SIDE, _ANALYSIS_SIDE))
        grey = rgb.convert("L")
        sat = rgb.convert("HSV").getchannel("S")

        histogram = grey.histogram()
        total = float(sum(histogram))
        white = sum(histogram[WHITE_LEVEL:]) / total
        midtones = sum(histogram[64:WHITE_LEVEL]) / total
        dark = sum(histogram[:96]) / total
        saturation = ImageStat.Stat(sat).mean[0] / 255.0

        score = BIAS + W_WHITE * white + W_SAT * saturation + W_MID * midtones + W_DARK * dark
        p_flat = 1.0 / (1.0 + math.exp(-score))
        if p_flat >= 0.5:
            return ImageKind.FLAT_SKETCH, p_flat
        return ImageKind.PHOTO, 1.0 - p_flat
