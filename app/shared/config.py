from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class ConfigError(RuntimeError):
    """Raised when required environment variables are missing or invalid."""


def _require_prefix(value: str, prefixes: tuple[str, ...]) -> str:
    if value == "":
        raise ValueError("value is empty")
    if not value.startswith(prefixes):
        raise ValueError(f"must start with {' or '.join(prefixes)}")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, case_sensitive=False, extra="ignore")

    database_url: str = Field(description="Async SQLAlchemy URL, postgresql+asyncpg://...")
    redis_url: str = Field(description="Celery broker/result backend and Redis checks, redis:// or rediss://")
    storage_backend: Literal["r2", "local"] = "r2"
    r2_endpoint: str | None = None
    r2_public_endpoint: str | None = Field(
        None,
        description="Host clients use for signed download links, e.g. http://localhost:9000",
    )
    r2_bucket: str | None = None
    r2_access_key_id: str | None = None
    r2_secret_access_key: SecretStr | None = None
    ip_hash_secret: SecretStr = Field(description="HMAC-SHA256 secret for client IPs, >= 32 characters")
    admin_api_key: SecretStr | None = Field(
        None,
        description="Bearer key for GET /v1/admin/jobs; empty = endpoint off (404); >= 32 chars in prod",
    )
    file_ttl_hours: int = Field(24, ge=0, description="Hours until uploads and job results expire")
    local_storage_dir: Path = Field(
        Path("/tmp/flat2vector-storage"),
        description="Used only when STORAGE_BACKEND=local",
    )
    vectorizer_script: Path = Field(
        Path(__file__).resolve().parents[2] / "sketch2vector_v3.py",
        description="Path to the user's vectoriser script, run as-is by the vector worker",
    )
    cors_origins: Annotated[list[str], NoDecode] = []
    env: Literal["dev", "test", "production"] = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field("INFO", description="Root log level")
    gemini_api_key: SecretStr | None = Field(
        None, description="Google Gemini API key; empty = built-in fake sketches"
    )
    gemini_model: str = Field("gemini-2.5-flash-image", description="Gemini model for sketch images")
    ai_enabled: bool = Field(True, description="Accept POST /v1/sketch-jobs")
    ai_cost_per_image_usd: float = Field(
        0.039,
        ge=0,
        description="Estimated cost of one generated image, for usage logs and the daily AI budget",
    )
    ai_daily_budget_usd: float = Field(5.0, ge=0, description="Daily cap on estimated AI spend (UTC day)")
    rate_limit_uploads_per_hour: int = Field(30, ge=1, description="Uploads per client IP per hour")
    rate_limit_sketch_jobs_per_day: int = Field(5, ge=1, description="Sketch jobs per client IP per day")
    rate_limit_vector_jobs_per_hour: int = Field(30, ge=1, description="Vector jobs per client IP per hour")
    rate_limit_reads_per_minute: int = Field(
        120, ge=1, description="Job/upload/option reads per client IP per minute"
    )
    sentry_dsn: SecretStr | None = Field(None, description="Sentry DSN; empty = error tracking off")
    metrics_port: int = Field(
        9100,
        ge=1,
        le=65535,
        description="Internal port of the Prometheus /metrics server (gunicorn master, each Celery worker)",
    )
    celery_visibility_timeout_s: int = Field(
        360,
        ge=1,
        description=(
            "Seconds before a task held by a dead worker is redelivered; "
            "must exceed the longest task (vector: 330 s)"
        ),
    )

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        return _require_prefix(value, ("postgresql+asyncpg://",))

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str) -> str:
        return _require_prefix(value, ("redis://", "rediss://"))

    @field_validator("r2_endpoint", "r2_public_endpoint")
    @classmethod
    def _check_r2_endpoints(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        return _require_prefix(value, ("http://", "https://"))

    @field_validator("ip_hash_secret")
    @classmethod
    def _check_ip_hash_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("must be at least 32 characters")
        return value

    @field_validator("gemini_api_key", mode="before")
    @classmethod
    def _empty_gemini_key_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("admin_api_key", mode="before")
    @classmethod
    def _empty_admin_api_key_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("sentry_dsn", mode="before")
    @classmethod
    def _empty_sentry_dsn_is_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @model_validator(mode="after")
    def _no_wildcard_cors_in_production(self) -> "Settings":
        if self.env == "production" and "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS must list explicit origins, not *, when ENV=production")
        return self

    @model_validator(mode="after")
    def _long_admin_key_in_production(self) -> "Settings":
        if (
            self.env == "production"
            and self.admin_api_key is not None
            and len(self.admin_api_key.get_secret_value()) < 32
        ):
            raise ValueError("ADMIN_API_KEY must be at least 32 characters when ENV=production")
        return self

    @model_validator(mode="after")
    def _require_gemini_key_in_production(self) -> "Settings":
        if self.env == "production" and self.ai_enabled and self.gemini_api_key is None:
            raise ValueError("GEMINI_API_KEY is required when AI_ENABLED=true in production")
        return self

    @model_validator(mode="after")
    def _require_r2_settings(self) -> "Settings":
        if self.storage_backend != "r2":
            return self
        secret = self.r2_secret_access_key.get_secret_value() if self.r2_secret_access_key else None
        required = {
            "R2_ENDPOINT": self.r2_endpoint,
            "R2_BUCKET": self.r2_bucket,
            "R2_ACCESS_KEY_ID": self.r2_access_key_id,
            "R2_SECRET_ACCESS_KEY": secret,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(
                "\n".join(
                    f"Missing required environment variable {name} (required when STORAGE_BACKEND=r2)"
                    for name in missing
                )
            )
        return self


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        lines: list[str] = []
        for err in exc.errors():
            msg = str(err["msg"]).removeprefix("Value error, ")
            if err["type"] == "missing":
                lines.append(f"Missing required environment variable {str(err['loc'][0]).upper()}")
            elif not err["loc"]:
                lines.append(msg)
            else:
                lines.append(f"Invalid environment variable {str(err['loc'][0]).upper()}: {msg}")
        raise ConfigError("\n".join(lines)) from None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
