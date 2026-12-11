from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.features.sketch_jobs.domain import (
    AiBudgetExhausted,
    AiBudgetUnavailable,
    AiUsage,
    BudgetReservation,
    seconds_until_utc_midnight,
    usd_to_micros,
)

GOOD = {"day": "2026-12-11", "images": 3, "unit_cost_micros": 39000}


def test_reservation_round_trip_and_amount() -> None:
    r = BudgetReservation("job_1", date(2026, 12, 11), 3, 39000)
    assert r.to_params() == GOOD
    assert r.amount_micros == 117000
    assert BudgetReservation.from_params("job_1", r.to_params()) == r


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "x",
        [],
        {},
        {**GOOD, "images": 0},
        {**GOOD, "images": True},
        {**GOOD, "images": "3"},
        {**GOOD, "images": 3.0},
        {**GOOD, "unit_cost_micros": -1},
        {**GOOD, "unit_cost_micros": False},
        {**GOOD, "unit_cost_micros": 0.5},
        {**GOOD, "day": "nope"},
        {**GOOD, "day": 20261211},
    ],
)
def test_reservation_from_params_rejects_bad_input(raw: Any) -> None:
    assert BudgetReservation.from_params("job_1", raw) is None


def test_zero_unit_cost_is_valid() -> None:
    r = BudgetReservation.from_params("j", {**GOOD, "unit_cost_micros": 0})
    assert r is not None and r.amount_micros == 0


def test_usd_to_micros() -> None:
    assert usd_to_micros(0.039) == 39000
    assert usd_to_micros(0.117) == 117000
    assert usd_to_micros(5.0) == 5_000_000


def test_usage_cost_is_quantised() -> None:
    usage = AiUsage(date(2026, 12, 11), calls=2, images=2, spent_micros=78000, reserved_micros=0)
    assert usage.estimated_cost_usd == Decimal("0.0780")


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 12, 11, 23, 59, 59, tzinfo=UTC), 1),
        (datetime(2026, 12, 11, 0, 0, 0, tzinfo=UTC), 86400),
        (datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC), 43200),
        (datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone(timedelta(hours=2))), 50400),
    ],
)
def test_seconds_until_utc_midnight(now: datetime, expected: int) -> None:
    assert seconds_until_utc_midnight(now) == expected


def test_seconds_until_utc_midnight_needs_an_aware_datetime() -> None:
    with pytest.raises(ValueError):
        seconds_until_utc_midnight(datetime(2026, 12, 11, 12, 0))


def test_budget_exhausted_error() -> None:
    err = AiBudgetExhausted(retry_after_s=18000)
    assert (err.code, err.status, err.problem_title()) == ("ai_budget_exhausted", 503, "AI budget used up")
    assert err.headers() == {"Retry-After": "18000"}
    assert err.message == (
        "Today's AI budget is used up. Try again in 5 h, after 00:00 UTC. "
        "Converting sketches to vectors still works."
    )


def test_budget_unavailable_error() -> None:
    err = AiBudgetUnavailable()
    assert (err.code, err.status) == ("service_unavailable", 503)
    assert err.message == "The AI budget could not be checked. Try again later."
    assert err.headers() == {}
