from pathlib import Path

import pytest

from app.features.uploads.adapters.heuristic_classifier import HeuristicImageClassifier
from app.features.uploads.domain import ImageKind
from tests.features.uploads.images import make_image
from tests.features.uploads.synthetic_kinds import flat_samples, photo_samples

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "kinds"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}
MIN_PER_CLASS = 10


@pytest.fixture(scope="module")
def flats() -> list[bytes]:
    return flat_samples(20, seed=1)


@pytest.fixture(scope="module")
def photos() -> list[bytes]:
    return photo_samples(20, seed=2)


def _images(folder: str) -> list[Path]:
    return sorted(p for p in (FIXTURES / folder).glob("*") if p.suffix.lower() in IMAGE_SUFFIXES)


def _wrong(items: list[bytes], expected: ImageKind) -> list[int]:
    classifier = HeuristicImageClassifier()
    return [i for i, data in enumerate(items) if classifier.classify(data)[0] is not expected]


def test_synthetic_accuracy_gate(flats: list[bytes], photos: list[bytes]) -> None:
    real_flats = [p.read_bytes() for p in _images("flat")]
    wrong_flat = _wrong(flats + real_flats, ImageKind.FLAT_SKETCH)
    wrong_photo = _wrong(photos, ImageKind.PHOTO)
    total = len(flats) + len(real_flats) + len(photos)
    accuracy = 1 - (len(wrong_flat) + len(wrong_photo)) / total
    assert accuracy >= 0.90, f"accuracy {accuracy:.3f}; misclassified flat={wrong_flat} photo={wrong_photo}"


def test_real_flat_fixtures() -> None:
    classifier = HeuristicImageClassifier()
    jacket_kind, jacket_conf = classifier.classify((FIXTURES / "flat" / "jacket_1.jpeg").read_bytes())
    assert jacket_kind is ImageKind.FLAT_SKETCH
    assert jacket_conf >= 0.80
    pant_kind, pant_conf = classifier.classify((FIXTURES / "flat" / "pant.jpeg").read_bytes())
    assert pant_kind is ImageKind.FLAT_SKETCH
    assert pant_conf >= 0.55


def test_output_contract(flats: list[bytes], photos: list[bytes]) -> None:
    classifier = HeuristicImageClassifier()
    for data in flats[:5] + photos[:5] + [make_image("PNG", mode="RGBA", color=(0, 0, 0, 0))]:
        kind, confidence = classifier.classify(data)
        assert kind in {ImageKind.PHOTO, ImageKind.FLAT_SKETCH}
        assert 0.5 <= confidence <= 1.0


def test_deterministic(photos: list[bytes]) -> None:
    classifier = HeuristicImageClassifier()
    assert classifier.classify(photos[0]) == classifier.classify(photos[0])
    assert classifier.classify(photos[0]) == HeuristicImageClassifier().classify(photos[0])


def test_accuracy_on_fixture_folders() -> None:
    flat_paths, photo_paths = _images("flat"), _images("photo")
    if len(flat_paths) < MIN_PER_CLASS or len(photo_paths) < MIN_PER_CLASS:
        pytest.skip("need >= 10 images per class in tests/fixtures/kinds/{flat,photo}")
    wrong_flat = _wrong([p.read_bytes() for p in flat_paths], ImageKind.FLAT_SKETCH)
    wrong_photo = _wrong([p.read_bytes() for p in photo_paths], ImageKind.PHOTO)
    total = len(flat_paths) + len(photo_paths)
    accuracy = 1 - (len(wrong_flat) + len(wrong_photo)) / total
    names = [flat_paths[i].name for i in wrong_flat] + [photo_paths[i].name for i in wrong_photo]
    assert accuracy >= 0.90, f"accuracy {accuracy:.3f}; misclassified: {names}"
