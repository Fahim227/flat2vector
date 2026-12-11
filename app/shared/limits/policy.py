"""Rate-limit buckets, windows, messages and ``enforce``. Stdlib and ``app.shared`` only."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.shared.config import Settings
from app.shared.errors import RateLimited
from app.shared.ports import RateLimitDecision, RateLimiter


class Bucket(StrEnum):
    UPLOADS = "uploads"
    SKETCH_JOBS = "sketch_jobs"
    VECTOR_JOBS = "vector_jobs"
    READS = "reads"


WINDOW_S: Mapping[Bucket, int] = {
    Bucket.UPLOADS: 3600,
    Bucket.SKETCH_JOBS: 86400,
    Bucket.VECTOR_JOBS: 3600,
    Bucket.READS: 60,
}

TITLES: Mapping[Bucket, str] = {
    Bucket.UPLOADS: "Too many uploads",
    Bucket.SKETCH_JOBS: "Too many sketch requests",
    Bucket.VECTOR_JOBS: "Too many vector jobs",
    Bucket.READS: "Too many requests",
}


@dataclass(frozen=True)
class Limit:
    count: int
    window_s: int


def limits_from_settings(settings: Settings) -> dict[Bucket, Limit]:
    counts = {
        Bucket.UPLOADS: settings.rate_limit_uploads_per_hour,
        Bucket.SKETCH_JOBS: settings.rate_limit_sketch_jobs_per_day,
        Bucket.VECTOR_JOBS: settings.rate_limit_vector_jobs_per_hour,
        Bucket.READS: settings.rate_limit_reads_per_minute,
    }
    return {bucket: Limit(counts[bucket], WINDOW_S[bucket]) for bucket in Bucket}


def format_wait(seconds: int) -> str:
    s = max(1, seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{math.ceil(s / 60)} min"
    hours, rest = divmod(s, 3600)
    minutes = math.ceil(rest / 60)
    if minutes == 60:
        hours += 1
        minutes = 0
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def rate_limit_detail(bucket: Bucket, limit: int, retry_after_s: int) -> str:
    wait = format_wait(retry_after_s)
    match bucket:
        case Bucket.UPLOADS:
            return f"You can upload {limit} images an hour. Try again in {wait}."
        case Bucket.SKETCH_JOBS:
            return f"You can generate {limit} sketch sets a day. Try again in {wait}."
        case Bucket.VECTOR_JOBS:
            return f"You can start {limit} vector jobs an hour. Try again in {wait}."
        case Bucket.READS:
            return f"You can make {limit} requests a minute. Try again in {wait}."


async def enforce(limiter: RateLimiter, bucket: Bucket, key: str) -> RateLimitDecision:
    decision = await limiter.hit(bucket.value, key)
    if not decision.allowed:
        raise RateLimited(
            rate_limit_detail(bucket, decision.limit, decision.retry_after_s),
            retry_after_s=decision.retry_after_s,
            title=TITLES[bucket],
        )
    return decision
