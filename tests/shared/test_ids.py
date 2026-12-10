import re

from app.shared.ids import RandomIds, new_id


def test_format() -> None:
    assert re.fullmatch(r"req_[0-9A-Za-z]{22}", new_id("req"))


def test_unique() -> None:
    assert len({new_id("req") for _ in range(1000)}) == 1000


def test_random_ids_format() -> None:
    assert re.fullmatch(r"upl_[0-9A-Za-z]{22}", RandomIds().new("upl"))
