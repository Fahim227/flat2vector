"""Guards the user's script. When the user changes `sketch2vector_v3.py` on purpose, updating
BASELINE/F1_MIN is the user's call, not an agent's.
"""

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from xml.etree import ElementTree

import cv2
import numpy as np
import pytest

from app.features.vector_jobs.adapters.sketch2vector_cli import Sketch2VectorCli
from app.features.vector_jobs.domain import VectorOptions
from app.shared.config import Settings
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.golden

JACKET = Path(__file__).resolve().parents[1] / "fixtures" / "kinds" / "flat" / "jacket_1.jpeg"

# Recorded 2026-12-10 with the unmodified script:
#   uv run python sketch2vector_v3.py tests/fixtures/kinds/flat/jacket_1.jpeg -o ref.svg --report
#   Outlines: 24  Seams: 126  Fine lines: 58  Stitch rows: 108  Hardware: 6  Zippers: 1  Fills: 0
#   Garment outer lines: 2
#   Accuracy (within 1.5px): drawing covered 99.9%, vector on-line 100.0%, F1 99.9%
BASELINE = {
    "outlines": 24,
    "seams": 126,
    "fine_lines": 58,
    "stitch_rows": 108,
    "hardware": 6,
    "zippers": 1,
    "fills": 0,
    "garments": 2,
}
F1_MIN = 99.0  # percent; the script's own report gave 99.9 on the baseline run
TOLERANCE = 0.05
EXACT = {"zippers", "garments"}
REQUIRED_GROUPS = {"Garment_1", "Garment_2", "Zippers", "Buttons"}


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
        storage_backend="local",
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


def _load_script(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("sketch2vector_v3_under_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ids(root: ElementTree.Element, children_only: bool) -> set[str]:
    nodes = list(root) if children_only else list(root.iter())
    return {n.attrib["id"] for n in nodes if "id" in n.attrib}


async def test_jacket_matches_baseline() -> None:
    import cairosvg  # here, not at module level: collection must work where libcairo is missing (make check)

    script = _settings().vectorizer_script
    image = JACKET.read_bytes()
    out = await Sketch2VectorCli(script, timeout_s=600).vectorize(
        image, "jpeg", VectorOptions(), lambda stage, percent: None
    )

    root = ElementTree.fromstring(out.svg)
    assert _ids(root, children_only=True) >= REQUIRED_GROUPS
    all_ids = _ids(root, children_only=False)
    assert {"Garment_1_Outer_Line", "Garment_2_Outer_Line"} <= all_ids

    assert out.layers["garments"] == 2
    for key, expected in BASELINE.items():
        actual = out.layers[key]
        if key in EXACT:
            assert actual == expected, key
        else:
            assert abs(actual - expected) <= expected * TOLERANCE, (key, actual, expected)

    original = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_GRAYSCALE)
    height, width = original.shape
    png = cairosvg.svg2png(bytestring=out.svg.encode("utf-8"), output_width=width, output_height=height)
    rendered = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    report = _load_script(script).accuracy_report(original, rendered)
    match = re.search(r"F1 (\d+\.\d)%", report)
    assert match is not None, report
    assert float(match.group(1)) >= F1_MIN, report
