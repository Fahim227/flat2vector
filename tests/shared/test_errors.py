from app.shared.errors import DomainError, InvalidState, NotFound


def test_base_defaults() -> None:
    err = DomainError("msg")
    assert (err.code, err.title, err.status) == ("domain_error", "Domain error", 400)
    assert err.message == "msg"
    assert str(err) == "msg"


def test_not_found() -> None:
    err = NotFound("nope")
    assert (err.code, err.status, err.message) == ("not_found", 404, "nope")


def test_invalid_state() -> None:
    err = InvalidState("bad")
    assert (err.code, err.status, err.message) == ("invalid_state", 409, "bad")
