from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.shared.errors import DomainError

SVG_CONTENT_TYPE = "image/svg+xml"
VECTORIZE_TIMEOUT_S = 140.0

VECTOR_STAGE_MESSAGES: Mapping[str, str] = {
    "preparing": "Preparing",
    "ink": "Ink",
    "centre_lines": "Centre lines",
    "stitching": "Weights, stitching, details",
    "curves": "Curves",
    "writing": "Writing SVG",
    "done": "Done",
}


class ExportFormat(StrEnum):
    SVG = "svg"


@dataclass(frozen=True)
class SourceImage:
    upload_id: str
    storage_key: str


@dataclass(frozen=True)
class VectorOutput:
    svg: str
    layers: dict[str, int]
    accuracy: float | None


@dataclass(frozen=True)
class VectorOptions:
    """``None``/``False`` means "do not pass the flag": the script's own defaults apply."""

    upscale: float | None = None
    threshold: int | None = None
    accuracy: float | None = None
    corner: float | None = None
    min_length: float | None = None
    no_details: bool = False
    no_fills: bool = False
    no_dashes: bool = False
    keep_widths: bool = False


class VectorizeFailed(DomainError):
    code = "vectorize_failed"
    title = "Vectorising failed"
    status = 500


class VectorizeTimeout(DomainError):
    code = "vectorize_timeout"
    title = "Vectorising timed out"
    status = 504


class SourceUnavailable(DomainError):
    code = "source_not_found"
    title = "Source not available"
    status = 404


def result_key(job_id: str, fmt: str) -> str:
    return f"results/{job_id}/vector.{fmt}"
