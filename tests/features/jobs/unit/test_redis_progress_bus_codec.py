import pytest

from app.features.jobs.adapters.redis_progress_bus import decode, encode
from app.features.jobs.domain import EventType, ProgressEvent
from app.features.jobs.state_machine import JobStatus


def _event(**overrides: object) -> ProgressEvent:
    args: dict[str, object] = {
        "seq": 7,
        "type": EventType.PROGRESS,
        "status": JobStatus.RUNNING,
        "stage": "ink",
        "progress": 5,
        "message": "Ink",
    }
    args.update(overrides)
    return ProgressEvent(**args)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "event",
    [
        _event(),
        _event(stage=None, message=None, seq=0),
        _event(message="Café — 墨", type=EventType.FAILED, status=JobStatus.FAILED),
        _event(
            type=EventType.COMPLETED, status=JobStatus.SUCCEEDED, stage="done", progress=100, message=None
        ),
    ],
)
def test_round_trip(event: ProgressEvent) -> None:
    assert decode(encode(event)) == event
    assert decode(encode(event).encode("utf-8")) == event


def test_encoding_is_compact_and_keeps_non_ascii() -> None:
    assert encode(_event(message="é")) == (
        '7|{"type":"progress","status":"running","stage":"ink","progress":5,"message":"é"}'
    )


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "garbage",
        "|{}",
        "x|{}",
        '1.5|{"type":"progress","status":"running","stage":null,"progress":0,"message":null}',
        '1|{"type":"nope","status":"running","stage":null,"progress":0,"message":null}',
        '1|{"type":"progress","status":"nope","stage":null,"progress":0,"message":null}',
        '1|{"type":"progress","status":"running","stage":null,"progress":"5","message":null}',
        '1|{"type":"progress","status":"running","stage":null,"progress":true,"message":null}',
        '1|{"type":"progress","status":"running","stage":3,"progress":0,"message":null}',
        '1|{"type":"progress","status":"running","stage":null,"progress":0}',
        "1|[1,2]",
        "1|not json",
        b"\xff\xfe|{}",
    ],
)
def test_malformed_returns_none(raw: str | bytes) -> None:
    assert decode(raw) is None
