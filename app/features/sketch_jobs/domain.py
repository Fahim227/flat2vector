import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar, Self

from app.features.jobs.domain import JobError
from app.shared.errors import DomainError, ServiceUnavailable
from app.shared.limits.policy import format_wait

OPTION_ID_RE = re.compile(r"^opt_[0-9A-Za-z]{22}$")
PROMPT_VERSION = "technical_flat_v1"
SKETCH_SIZE = 1024
START_PROGRESS = 10
GENERATING_SPAN = 80  # START_PROGRESS + GENERATING_SPAN = 90 = cap before completion
SKETCH_STAGE_MESSAGES: Mapping[str, str] = {"generating": "Drawing flat sketches"}
JOB_NOT_RUNNING = "job_not_running"  # internal outcome code, never a job error code


class SketchStyle(StrEnum):
    """The declaration order is the canonical order."""

    TECHNICAL = "technical"
    CLEAN = "clean"
    BOLD = "bold"


ALL_STYLES: tuple[SketchStyle, ...] = tuple(SketchStyle)


class GarmentType(StrEnum):
    AUTO = "auto"
    POLO = "polo"
    T_SHIRT = "t_shirt"
    SHIRT = "shirt"
    TROUSERS = "trousers"
    JACKET = "jacket"


ALL_GARMENTS: tuple[GarmentType, ...] = tuple(GarmentType)


@dataclass(frozen=True)
class SketchParams:
    garment: GarmentType = GarmentType.AUTO
    styles: tuple[SketchStyle, ...] = ALL_STYLES
    prompt_version: str = PROMPT_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.garment, GarmentType):
            raise ValueError("garment must be a GarmentType")
        if not self.styles:
            raise ValueError("styles must not be empty")
        if len(self.styles) > len(ALL_STYLES):
            raise ValueError(f"styles must have at most {len(ALL_STYLES)} items")
        if not all(isinstance(s, SketchStyle) for s in self.styles):
            raise ValueError("styles must be SketchStyle values")
        if len(set(self.styles)) != len(self.styles):
            raise ValueError("styles must not contain duplicates")

    def to_params(self) -> dict[str, Any]:
        return {
            "garment_type": self.garment.value,
            "styles": [s.value for s in self.styles],
            "prompt_version": self.prompt_version,
        }

    @classmethod
    def from_params(cls, raw: Mapping[str, Any]) -> Self:
        defaults = cls()
        garment = raw.get("garment_type")
        styles = raw.get("styles")
        version = raw.get("prompt_version", defaults.prompt_version)
        if not isinstance(version, str):
            raise ValueError("prompt_version must be a string")
        if styles is not None and not isinstance(styles, list | tuple):
            raise ValueError("styles must be a list")
        return cls(
            garment=defaults.garment if garment is None else GarmentType(garment),
            styles=defaults.styles if styles is None else tuple(SketchStyle(s) for s in styles),
            prompt_version=version,
        )


@dataclass(frozen=True)
class PhotoSource:
    upload_id: str
    storage_key: str


def sketch_key(job_id: str, style: SketchStyle) -> str:
    return f"sketches/{job_id}/{style.value}.png"


def next_progress(current: int, n_styles: int) -> int:
    return min(START_PROGRESS + GENERATING_SPAN, current + GENERATING_SPAN // n_styles)


@dataclass(frozen=True)
class SketchOption:
    id: str
    job_id: str
    style: SketchStyle
    storage_key: str
    width: int
    height: int
    created_at: datetime

    @classmethod
    def new(cls, *, id: str, job_id: str, style: SketchStyle, width: int, height: int, now: datetime) -> Self:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        return cls(
            id=id,
            job_id=job_id,
            style=style,
            storage_key=sketch_key(job_id, style),
            width=width,
            height=height,
            created_at=now.replace(microsecond=0),
        )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class StyleOutcome:
    style: SketchStyle
    ok: bool
    option_id: str | None = None
    error: str | None = (
        None  # a SketchGenerationError code, "source_not_found", "internal_error" or JOB_NOT_RUNNING
    )
    calls: int = 0  # generator calls made for this style, all attempts
    retry: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "style": self.style.value,
            "ok": self.ok,
            "option_id": self.option_id,
            "error": self.error,
            "calls": self.calls,
            "retry": self.retry,
        }

    @classmethod
    def from_dict(cls, raw: object) -> Self | None:
        if not isinstance(raw, dict) or set(raw) != {"style", "ok", "option_id", "error", "calls", "retry"}:
            return None
        try:
            style = SketchStyle(raw["style"])
        except ValueError:
            return None
        ok, retry, calls = raw["ok"], raw["retry"], raw["calls"]
        option_id, error = raw["option_id"], raw["error"]
        if not isinstance(ok, bool) or not isinstance(retry, bool) or not _is_int(calls):
            return None
        if (option_id is not None and not isinstance(option_id, str)) or (
            error is not None and not isinstance(error, str)
        ):
            return None
        return cls(style=style, ok=ok, option_id=option_id, error=error, calls=calls, retry=retry)


def build_sketch_result(
    options: Sequence[SketchOption],
    failed: Sequence[SketchStyle],
    calls: int,
    cost_per_image_usd: float,
) -> dict[str, Any]:
    order = {s: i for i, s in enumerate(ALL_STYLES)}
    return {
        "options": [
            {
                "id": o.id,
                "style": o.style.value,
                "storage_key": o.storage_key,
                "width": o.width,
                "height": o.height,
            }
            for o in sorted(options, key=lambda o: order[o.style])
        ],
        "failed_styles": [s.value for s in sorted(failed, key=lambda s: order[s])],
        "usage": {
            "calls": calls,
            "images": len(options),
            "estimated_cost_usd": round(len(options) * cost_per_image_usd, 4),
        },
    }


SKETCH_FAILURE_DETAILS: Mapping[str, str] = {
    "ai_refused": "The AI could not draw a flat sketch from this photo.",
    "ai_unavailable": "The AI service is unavailable. Try again later.",
    "ai_timeout": "The AI service took too long to answer. Try again later.",
    "ai_request_rejected": "The AI service rejected the request.",
    "source_not_found": "The photo is no longer available.",
    "internal_error": "Unexpected error while processing the job.",
}


def sketch_failure(codes: Sequence[str]) -> JobError:
    """One code per failed style; ``job_not_running`` and unknown codes count as ``internal_error``."""
    normalised = {c if c in SKETCH_FAILURE_DETAILS else "internal_error" for c in codes}
    if len(normalised) == 1:
        code = next(iter(normalised))
        return JobError(code, SKETCH_FAILURE_DETAILS[code])
    return JobError("sketch_failed", "None of the sketches could be made.")


class AiDisabled(DomainError):
    code = "ai_disabled"
    title = "AI sketches unavailable"
    status = 503


class SketchGenerationError(DomainError):
    code = "ai_error"
    title = "AI error"
    status = 502
    retryable: ClassVar[bool] = False


class AiRefused(SketchGenerationError):
    code = "ai_refused"
    title = "AI refused"
    status = 502
    retryable = False


class AiUnavailable(SketchGenerationError):
    code = "ai_unavailable"
    title = "AI unavailable"
    status = 503
    retryable = True


class AiTimeout(AiUnavailable):
    code = "ai_timeout"
    title = "AI timed out"
    status = 504
    retryable = True


class AiRequestRejected(SketchGenerationError):
    code = "ai_request_rejected"
    title = "AI request rejected"
    status = 502
    retryable = False


class SourceUnavailable(DomainError):
    code = "source_not_found"
    title = "Source not available"
    status = 404


MICROS_PER_USD = 1_000_000


def usd_to_micros(usd: float) -> int:
    return round(usd * MICROS_PER_USD)


@dataclass(frozen=True)
class BudgetReservation:
    job_id: str
    day: date  # UTC day reserved on; settle charges the same day
    images: int  # >= 1
    unit_cost_micros: int  # >= 0, price per image when reserved

    @property
    def amount_micros(self) -> int:
        return self.images * self.unit_cost_micros

    def to_params(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat(),
            "images": self.images,
            "unit_cost_micros": self.unit_cost_micros,
        }

    @classmethod
    def from_params(cls, job_id: str, raw: object) -> Self | None:
        if not isinstance(raw, dict):
            return None
        images, cost, day_raw = raw.get("images"), raw.get("unit_cost_micros"), raw.get("day")
        if not _is_int(images) or not _is_int(cost) or not isinstance(day_raw, str):
            return None
        assert isinstance(images, int) and isinstance(cost, int)
        if images < 1 or cost < 0:
            return None
        try:
            day = date.fromisoformat(day_raw)
        except ValueError:
            return None
        return cls(job_id=job_id, day=day, images=images, unit_cost_micros=cost)


@dataclass(frozen=True)
class AiUsage:
    day: date
    calls: int
    images: int
    spent_micros: int
    reserved_micros: int

    @property
    def estimated_cost_usd(self) -> Decimal:
        return (Decimal(self.spent_micros) / MICROS_PER_USD).quantize(Decimal("0.0001"))


def seconds_until_utc_midnight(now: datetime) -> int:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    utc = now.astimezone(UTC)
    midnight = datetime.combine(utc.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    return max(1, int((midnight - utc).total_seconds()))


class AiBudgetExhausted(DomainError):
    code = "ai_budget_exhausted"
    title = "AI budget used up"
    status = 503

    def __init__(self, *, retry_after_s: int) -> None:
        self.retry_after_s = max(1, retry_after_s)
        super().__init__(
            f"Today's AI budget is used up. Try again in {format_wait(self.retry_after_s)}, "
            "after 00:00 UTC. Converting sketches to vectors still works."
        )

    def headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.retry_after_s)}


class AiBudgetUnavailable(ServiceUnavailable):
    def __init__(self) -> None:
        super().__init__("The AI budget could not be checked. Try again later.")
