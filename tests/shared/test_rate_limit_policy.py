import pytest

from app.shared.config import Settings
from app.shared.errors import RateLimited
from app.shared.limits.policy import (
    TITLES,
    WINDOW_S,
    Bucket,
    Limit,
    enforce,
    format_wait,
    limits_from_settings,
    rate_limit_detail,
)
from tests.fakes import FakeRateLimiter


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "1 s"),
        (1, "1 s"),
        (59, "59 s"),
        (60, "1 min"),
        (61, "2 min"),
        (3599, "60 min"),
        (3600, "1 h"),
        (3660, "1 h 1 min"),
        (11520, "3 h 12 min"),
        (11521, "3 h 13 min"),
        (18000, "5 h"),
        (86400, "24 h"),
    ],
)
def test_format_wait(seconds: int, expected: str) -> None:
    assert format_wait(seconds) == expected


def test_format_wait_rolls_minutes_over_into_hours() -> None:
    assert format_wait(7199) == "2 h"  # 1 h 59.98 min rounds up to 2 h


def test_rate_limit_detail_texts() -> None:
    assert (
        rate_limit_detail(Bucket.SKETCH_JOBS, 5, 11520)
        == "You can generate 5 sketch sets a day. Try again in 3 h 12 min."
    )
    assert rate_limit_detail(Bucket.UPLOADS, 30, 59) == "You can upload 30 images an hour. Try again in 59 s."
    assert (
        rate_limit_detail(Bucket.VECTOR_JOBS, 30, 61)
        == "You can start 30 vector jobs an hour. Try again in 2 min."
    )
    assert (
        rate_limit_detail(Bucket.READS, 120, 18000) == "You can make 120 requests a minute. Try again in 5 h."
    )


def test_limits_from_settings(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={
            "rate_limit_uploads_per_hour": 1,
            "rate_limit_sketch_jobs_per_day": 2,
            "rate_limit_vector_jobs_per_hour": 3,
            "rate_limit_reads_per_minute": 4,
        }
    )
    assert limits_from_settings(settings) == {
        Bucket.UPLOADS: Limit(1, 3600),
        Bucket.SKETCH_JOBS: Limit(2, 86400),
        Bucket.VECTOR_JOBS: Limit(3, 3600),
        Bucket.READS: Limit(4, 60),
    }
    assert set(WINDOW_S) == set(TITLES) == set(Bucket)


async def test_enforce_returns_the_allowed_decision() -> None:
    limiter = FakeRateLimiter(limit=3)
    decision = await enforce(limiter, Bucket.UPLOADS, "ip")
    assert (decision.allowed, decision.limit, decision.remaining) == (True, 3, 2)
    assert limiter.hits == [("uploads", "ip")]


@pytest.mark.parametrize("bucket", list(Bucket))
async def test_enforce_raises_rate_limited_when_denied(bucket: Bucket) -> None:
    limiter = FakeRateLimiter(limit=1, retry_after_s=11520)
    await enforce(limiter, bucket, "ip")
    with pytest.raises(RateLimited) as exc:
        await enforce(limiter, bucket, "ip")
    err = exc.value
    assert err.status == 429
    assert err.code == "rate_limited"
    assert err.problem_title() == TITLES[bucket]
    assert err.headers() == {"Retry-After": "11520"}
    assert err.message == rate_limit_detail(bucket, 1, 11520)


async def test_zero_retry_after_becomes_one() -> None:
    limiter = FakeRateLimiter(limit=1, retry_after_s=0)
    await enforce(limiter, Bucket.READS, "ip")
    with pytest.raises(RateLimited) as exc:
        await enforce(limiter, Bucket.READS, "ip")
    assert exc.value.headers() == {"Retry-After": "1"}
    assert "1 s" in exc.value.message
