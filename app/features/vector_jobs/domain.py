from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Self

from app.shared.errors import DomainError

VECTORIZE_TIMEOUT_S = 300.0

# (stage, progress) reported by the runner, in pipeline order
LOADING_SOURCE: tuple[str, int] = ("loading_source", 2)
STARTING_VECTORIZER: tuple[str, int] = ("starting_vectorizer", 4)
EXPORTING: tuple[str, int] = ("exporting", 90)
SAVING_FILES: tuple[str, int] = ("saving_files", 95)

VECTOR_STAGE_MESSAGES: Mapping[str, str] = {  # pipeline order
    "preparing": "Preparing",
    "loading_source": "Loading the image",
    "starting_vectorizer": "Starting the vectoriser",
    "ink": "Ink",
    "centre_lines": "Centre lines",
    "stitching": "Weights, stitching, details",
    "curves": "Curves",
    "writing": "Writing SVG",
    "exporting": "Exporting files",
    "saving_files": "Saving files",
    "done": "Done",
}

SOURCE_LOAD_FAILED = "The image could not be loaded from storage. Please try again."
RESULT_SAVE_FAILED = "The result files could not be saved. Please try again."
VECTORIZER_UNAVAILABLE = "The vectoriser could not be started on the server."
VECTORIZER_OUT_OF_MEMORY = (
    "The server ran out of memory while converting this image. Please try again in a few minutes."
)


class ExportFormat(StrEnum):
    """The declaration order is the canonical export order. ZIP must stay last."""

    SVG = "svg"
    PDF = "pdf"
    EPS = "eps"
    PNG = "png"
    ZIP = "zip"


ALL_FORMATS: tuple[ExportFormat, ...] = tuple(ExportFormat)


class SourceKind(StrEnum):
    UPLOAD = "upload"
    SKETCH_OPTION = "sketch_option"


@dataclass(frozen=True)
class SourceRef:
    """What a vector job converts: an upload or an AI sketch option."""

    kind: SourceKind
    id: str

    @classmethod
    def upload(cls, upload_id: str) -> Self:
        return cls(SourceKind.UPLOAD, upload_id)

    @classmethod
    def sketch_option(cls, option_id: str) -> Self:
        return cls(SourceKind.SKETCH_OPTION, option_id)

    @classmethod
    def for_job(cls, upload_id: str, sketch_option_id: str | None) -> Self:
        if sketch_option_id is not None:
            return cls.sketch_option(sketch_option_id)
        return cls.upload(upload_id)

    def to_params(self) -> dict[str, str]:
        if self.kind is SourceKind.UPLOAD:
            return {"type": "upload", "upload_id": self.id}
        return {"type": "sketch_option", "sketch_option_id": self.id}


@dataclass(frozen=True)
class SourceImage:
    upload_id: str
    storage_key: str
    sketch_option_id: str | None = None


@dataclass(frozen=True)
class VectorOutput:
    svg: str
    layers: dict[str, int]
    accuracy: float | None


@dataclass(frozen=True)
class VectorOptions:
    detect_stitching: bool = True  # False -> --no-dashes
    separate_hardware: bool = True  # False -> --no-details
    keep_line_weights: bool = False  # True -> --keep-widths
    formats: tuple[ExportFormat, ...] = ALL_FORMATS

    def __post_init__(self) -> None:
        if not self.formats:
            raise ValueError("formats must not be empty")
        if not all(isinstance(f, ExportFormat) for f in self.formats):
            raise ValueError("formats must be ExportFormat values")
        if len(set(self.formats)) != len(self.formats):
            raise ValueError("formats must not contain duplicates")

    def to_params(self) -> dict[str, Any]:
        return {
            "detect_stitching": self.detect_stitching,
            "separate_hardware": self.separate_hardware,
            "keep_line_weights": self.keep_line_weights,
            "formats": [f.value for f in self.formats],
        }

    @classmethod
    def from_params(cls, raw: Mapping[str, Any] | None) -> Self:
        if raw is None:
            return cls()
        defaults = cls()
        formats = raw.get("formats")
        return cls(
            detect_stitching=raw.get("detect_stitching", defaults.detect_stitching),
            separate_hardware=raw.get("separate_hardware", defaults.separate_hardware),
            keep_line_weights=raw.get("keep_line_weights", defaults.keep_line_weights),
            formats=defaults.formats if formats is None else tuple(ExportFormat(f) for f in formats),
        )


def export_order(formats: Iterable[ExportFormat]) -> list[ExportFormat]:
    wanted = set(formats)
    return [f for f in ExportFormat if f in wanted]


@dataclass(frozen=True)
class Layer:
    name: str
    paths: int


# (summary key from the script, layer name), in output order
LAYER_NAMES: tuple[tuple[str, str], ...] = (
    ("garments", "Outer lines"),
    ("outlines", "Outlines"),
    ("seams", "Seams"),
    ("fine_lines", "Fine lines"),
    ("stitch_rows", "Stitching"),
    ("fills", "Fills"),
    ("zippers", "Zippers"),
    ("hardware", "Buttons"),
)


def layer_summary(counts: Mapping[str, int]) -> tuple[Layer, ...]:
    return tuple(Layer(name, counts[key]) for key, name in LAYER_NAMES if key in counts and counts[key] > 0)


@dataclass(frozen=True)
class ExportInput:
    job_id: str
    svg: str
    layers: tuple[Layer, ...]
    garments: int | None
    accuracy: float | None
    files: Mapping[ExportFormat, bytes]  # formats already exported for this job (never ZIP)


def build_result(files: Mapping[ExportFormat, str], out: VectorOutput) -> dict[str, Any]:
    return {
        "files": {fmt.value: key for fmt, key in files.items()},
        "garments": out.layers.get("garments"),
        "layers": [{"name": layer.name, "paths": layer.paths} for layer in layer_summary(out.layers)],
        "accuracy": {"line_f1": out.accuracy} if out.accuracy is not None else None,
    }


class ExportFailed(DomainError):
    code = "export_failed"
    title = "Export failed"
    status = 500


class UnsupportedFormat(DomainError):
    code = "unsupported_format"
    title = "Unsupported format"
    status = 500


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


class StorageUnavailable(DomainError):
    code = "storage_unavailable"
    title = "Storage unavailable"
    status = 503


class VectorizerUnavailable(DomainError):
    code = "vectorizer_unavailable"
    title = "Vectoriser unavailable"
    status = 500


class VectorizerOutOfMemory(DomainError):
    """The vectoriser was killed with SIGKILL from outside (in practice the kernel OOM killer)."""

    code = "vectorizer_out_of_memory"
    title = "Server out of memory"
    status = 503


def result_prefix(job_id: str) -> str:
    return f"results/{job_id}/"


def result_key(job_id: str, fmt: str) -> str:
    return f"{result_prefix(job_id)}vector.{fmt}"
