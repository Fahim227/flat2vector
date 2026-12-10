from datetime import UTC, datetime

import pytest

from app.features.jobs.domain import JobError
from app.features.sketch_jobs.domain import (
    ALL_GARMENTS,
    ALL_STYLES,
    JOB_NOT_RUNNING,
    AiDisabled,
    AiRefused,
    AiRequestRejected,
    AiTimeout,
    AiUnavailable,
    GarmentType,
    SketchGenerationError,
    SketchOption,
    SketchParams,
    SketchStyle,
    SourceUnavailable,
    StyleOutcome,
    build_sketch_result,
    next_progress,
    sketch_failure,
    sketch_key,
)

NOW = datetime(2026, 5, 6, 7, 8, 9, 123456, tzinfo=UTC)


def _option(style: SketchStyle, n: int) -> SketchOption:
    return SketchOption.new(
        id="opt_" + str(n).zfill(22), job_id="job_x", style=style, width=1024, height=1024, now=NOW
    )


def test_params_defaults() -> None:
    p = SketchParams()
    assert p.garment is GarmentType.AUTO
    assert p.styles == ALL_STYLES == (SketchStyle.TECHNICAL, SketchStyle.CLEAN, SketchStyle.BOLD)
    assert p.prompt_version == "technical_flat_v1"
    assert ALL_GARMENTS[0] is GarmentType.AUTO


@pytest.mark.parametrize(
    "kwargs",
    [
        {"styles": ()},
        {"styles": (SketchStyle.BOLD,) * 2},
        {"styles": (*ALL_STYLES, SketchStyle.BOLD)},
        {"styles": ("bold",)},
        {"garment": "jacket"},
    ],
)
def test_params_rejects_bad_values(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        SketchParams(**kwargs)  # type: ignore[arg-type]


def test_params_round_trip_keeps_request_order() -> None:
    p = SketchParams(GarmentType.JACKET, (SketchStyle.BOLD, SketchStyle.TECHNICAL))
    raw = p.to_params()
    assert raw == {
        "garment_type": "jacket",
        "styles": ["bold", "technical"],
        "prompt_version": "technical_flat_v1",
    }
    assert SketchParams.from_params(raw) == p


def test_from_params_defaults_and_errors() -> None:
    assert SketchParams.from_params({}) == SketchParams()
    for bad in ({"garment_type": "hat"}, {"styles": ["sepia"]}, {"styles": "bold"}, {"prompt_version": 1}):
        with pytest.raises(ValueError):
            SketchParams.from_params(bad)


@pytest.mark.parametrize(
    ("n", "steps"),
    [(1, [10, 90]), (2, [10, 50, 90]), (3, [10, 36, 62, 88])],
)
def test_next_progress(n: int, steps: list[int]) -> None:
    seen = [10]
    for _ in range(len(steps) - 1):
        seen.append(next_progress(seen[-1], n))
    assert seen == steps


def test_next_progress_is_capped() -> None:
    assert next_progress(88, 1) == 90
    assert next_progress(90, 3) == 90


def test_sketch_key() -> None:
    assert sketch_key("job_x", SketchStyle.CLEAN) == "sketches/job_x/clean.png"


def test_option_new() -> None:
    o = _option(SketchStyle.BOLD, 1)
    assert o.storage_key == "sketches/job_x/bold.png"
    assert o.created_at == NOW.replace(microsecond=0)
    with pytest.raises(ValueError):
        SketchOption.new(
            id="o", job_id="j", style=SketchStyle.BOLD, width=1, height=1, now=datetime(2026, 1, 1)
        )


def test_outcome_round_trip() -> None:
    o = StyleOutcome(SketchStyle.CLEAN, ok=True, option_id="opt_1", calls=2)
    assert o.to_dict() == {
        "style": "clean",
        "ok": True,
        "option_id": "opt_1",
        "error": None,
        "calls": 2,
        "retry": False,
    }
    assert StyleOutcome.from_dict(o.to_dict()) == o


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "x",
        {},
        {"style": "sepia", "ok": True, "option_id": None, "error": None, "calls": 0, "retry": False},
        {"style": "bold", "ok": True, "option_id": None, "error": None, "calls": True, "retry": False},
        {"style": "bold", "ok": 1, "option_id": None, "error": None, "calls": 0, "retry": False},
        {"style": "bold", "ok": True, "option_id": 3, "error": None, "calls": 0, "retry": False},
        {"style": "bold", "ok": True, "option_id": None, "error": None, "calls": 0},
        {"style": "bold", "ok": True, "option_id": None, "error": None, "calls": 0, "retry": False, "x": 1},
    ],
)
def test_outcome_from_dict_rejects_other_shapes(raw: object) -> None:
    assert StyleOutcome.from_dict(raw) is None


def test_build_sketch_result_exact() -> None:
    options = [_option(SketchStyle.BOLD, 3), _option(SketchStyle.TECHNICAL, 1), _option(SketchStyle.CLEAN, 2)]
    assert build_sketch_result(options, [], 3, 0.039) == {
        "options": [
            {
                "id": "opt_" + str(n).zfill(22),
                "style": s,
                "storage_key": f"sketches/job_x/{s}.png",
                "width": 1024,
                "height": 1024,
            }
            for n, s in ((1, "technical"), (2, "clean"), (3, "bold"))
        ],
        "failed_styles": [],
        "usage": {"calls": 3, "images": 3, "estimated_cost_usd": 0.117},
    }


def test_build_sketch_result_failed_styles_in_canonical_order() -> None:
    result = build_sketch_result([], [SketchStyle.BOLD, SketchStyle.TECHNICAL], 0, 0.039)
    assert result["failed_styles"] == ["technical", "bold"]


def test_sketch_failure() -> None:
    assert sketch_failure(["ai_refused", "ai_refused"]) == JobError(
        "ai_refused", "The AI could not draw a flat sketch from this photo."
    )
    assert sketch_failure(["ai_refused", "ai_timeout"]) == JobError(
        "sketch_failed", "None of the sketches could be made."
    )
    assert sketch_failure([JOB_NOT_RUNNING]).code == "internal_error"
    assert sketch_failure(["weird", "internal_error"]).code == "internal_error"


@pytest.mark.parametrize(
    ("cls", "code", "status", "retryable"),
    [
        (SketchGenerationError, "ai_error", 502, False),
        (AiRefused, "ai_refused", 502, False),
        (AiUnavailable, "ai_unavailable", 503, True),
        (AiTimeout, "ai_timeout", 504, True),
        (AiRequestRejected, "ai_request_rejected", 502, False),
    ],
)
def test_generation_errors(cls: type[SketchGenerationError], code: str, status: int, retryable: bool) -> None:
    assert (cls.code, cls.status, cls.retryable) == (code, status, retryable)
    assert issubclass(AiTimeout, AiUnavailable)


def test_other_errors() -> None:
    assert (AiDisabled.code, AiDisabled.status) == ("ai_disabled", 503)
    assert (SourceUnavailable.code, SourceUnavailable.status) == ("source_not_found", 404)
