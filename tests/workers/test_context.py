from types import SimpleNamespace

from app.workers.context import request_id_from


def test_attribute() -> None:
    assert request_id_from(SimpleNamespace(request_id="req-1")) == "req-1"


def test_headers_dict() -> None:
    assert request_id_from(SimpleNamespace(headers={"request_id": "req-2"})) == "req-2"


def test_missing() -> None:
    assert request_id_from(SimpleNamespace()) is None
    assert request_id_from(SimpleNamespace(headers=None)) is None
    assert request_id_from(SimpleNamespace(headers={})) is None


def test_invalid() -> None:
    assert request_id_from(SimpleNamespace(request_id="bad id!")) is None
    assert request_id_from(SimpleNamespace(headers={"request_id": "x" * 200})) is None
    assert request_id_from(SimpleNamespace(request_id=123)) is None
