from collections.abc import Callable
from pathlib import Path

import pytest

from app.shared.config import ConfigError, get_settings, load_settings

DB = "postgresql+asyncpg://u:p@h:5432/d"
REDIS = "redis://h:6379/0"
IP_SECRET = "s" * 32
BASE = {
    "R2_ENDPOINT": "http://m:9000",
    "R2_BUCKET": "b",
    "R2_ACCESS_KEY_ID": "k",
    "R2_SECRET_ACCESS_KEY": "topsecret",
    "IP_HASH_SECRET": IP_SECRET,
}


def test_loads_all_vars_from_env(env: Callable[..., None]) -> None:
    env(
        DATABASE_URL=DB,
        REDIS_URL=REDIS,
        STORAGE_BACKEND="r2",
        CORS_ORIGINS="https://a.test",
        ENV="production",
        AI_ENABLED="false",
        LOG_LEVEL="DEBUG",
        **BASE,
    )
    s = load_settings()
    assert (s.database_url, s.redis_url, s.log_level, s.env) == (DB, REDIS, "DEBUG", "production")
    assert s.storage_backend == "r2"
    assert (s.r2_endpoint, s.r2_bucket, s.r2_access_key_id) == ("http://m:9000", "b", "k")
    assert s.r2_secret_access_key is not None
    assert s.r2_secret_access_key.get_secret_value() == "topsecret"
    assert s.cors_origins == ["https://a.test"]


def test_defaults(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    s = load_settings()
    assert s.storage_backend == "r2"
    assert s.env == "dev"
    assert s.log_level == "INFO"
    assert s.cors_origins == []


def test_missing_database_url_names_variable(env: Callable[..., None]) -> None:
    env(REDIS_URL=REDIS, **BASE)
    with pytest.raises(ConfigError, match="Missing required environment variable DATABASE_URL"):
        load_settings()


def test_missing_redis_url_names_variable(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, **BASE)
    with pytest.raises(ConfigError, match="Missing required environment variable REDIS_URL"):
        load_settings()


def test_empty_value_is_rejected_with_variable_name(env: Callable[..., None]) -> None:
    env(DATABASE_URL="", REDIS_URL=REDIS, **BASE)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "DATABASE_URL" in str(exc.value)
    assert "empty" in str(exc.value)


def test_wrong_database_scheme(env: Callable[..., None]) -> None:
    env(DATABASE_URL="postgresql://u:p@h/d", REDIS_URL=REDIS, **BASE)
    with pytest.raises(ConfigError, match="Invalid environment variable DATABASE_URL"):
        load_settings()


def test_wrong_redis_scheme(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL="http://h", **BASE)
    with pytest.raises(ConfigError, match="Invalid environment variable REDIS_URL"):
        load_settings()


def test_both_urls_missing_gives_two_lines(env: Callable[..., None]) -> None:
    env(**BASE)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    lines = str(exc.value).splitlines()
    assert len(lines) == 2
    assert any("DATABASE_URL" in ln for ln in lines)
    assert any("REDIS_URL" in ln for ln in lines)


def test_r2_requires_bucket(env: Callable[..., None]) -> None:
    r2 = {k: v for k, v in BASE.items() if k != "R2_BUCKET"}
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **r2)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert str(exc.value) == (
        "Missing required environment variable R2_BUCKET (required when STORAGE_BACKEND=r2)"
    )


def test_local_backend_needs_no_r2_vars(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, STORAGE_BACKEND="local", IP_HASH_SECRET=IP_SECRET)
    assert load_settings().storage_backend == "local"


def test_defaults_for_new_settings(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    s = load_settings()
    assert s.file_ttl_hours == 24
    assert s.local_storage_dir == Path("/tmp/flat2vector-storage")


def test_missing_ip_hash_secret_names_variable(env: Callable[..., None]) -> None:
    base = {k: v for k, v in BASE.items() if k != "IP_HASH_SECRET"}
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **base)
    with pytest.raises(ConfigError, match="Missing required environment variable IP_HASH_SECRET"):
        load_settings()


def test_short_ip_hash_secret_rejected(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **{**BASE, "IP_HASH_SECRET": "x" * 31})
    with pytest.raises(ConfigError, match="IP_HASH_SECRET: must be at least 32 characters"):
        load_settings()


def test_ip_hash_secret_not_in_repr(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    assert IP_SECRET not in repr(load_settings())


def test_file_ttl_hours_accepts_zero(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, FILE_TTL_HOURS="0", **BASE)
    assert load_settings().file_ttl_hours == 0


def test_file_ttl_hours_rejects_negative(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, FILE_TTL_HOURS="-1", **BASE)
    with pytest.raises(ConfigError, match="FILE_TTL_HOURS"):
        load_settings()


def test_local_storage_dir_from_env(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, LOCAL_STORAGE_DIR="/data/x", **BASE)
    assert load_settings().local_storage_dir == Path("/data/x")


def test_cors_origins_comma_separated(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CORS_ORIGINS="https://a.test, https://b.test", **BASE)
    assert load_settings().cors_origins == ["https://a.test", "https://b.test"]


def test_cors_origins_empty_string(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CORS_ORIGINS="", **BASE)
    assert load_settings().cors_origins == []


def test_secret_not_in_repr(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    assert "topsecret" not in repr(load_settings())


def test_get_settings_is_cached(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    assert get_settings() is get_settings()


def test_ai_defaults(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    s = load_settings()
    assert s.ai_enabled is True
    assert s.gemini_api_key is None
    assert s.gemini_model == "gemini-2.5-flash-image"
    assert s.ai_cost_per_image_usd == 0.039


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_gemini_key_means_no_key(env: Callable[..., None], value: str) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, GEMINI_API_KEY=value, **BASE)
    assert load_settings().gemini_api_key is None


def test_gemini_key_is_secret_and_ai_enabled_parses(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, GEMINI_API_KEY="g-secret-key", AI_ENABLED="true", **BASE)
    s = load_settings()
    assert s.ai_enabled is True
    assert s.gemini_api_key is not None
    assert s.gemini_api_key.get_secret_value() == "g-secret-key"
    assert "g-secret-key" not in repr(s)


def test_production_with_ai_needs_a_key(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="true", **BASE)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_settings()


def test_production_with_ai_and_a_key_is_fine(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="true", GEMINI_API_KEY="k", **BASE)
    assert load_settings().ai_enabled is True


def test_production_with_default_ai_needs_a_key(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", **BASE)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_settings()


def test_production_with_ai_off_needs_no_key(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="false", **BASE)
    s = load_settings()
    assert s.gemini_api_key is None
    assert s.ai_enabled is False


def test_budget_and_rate_limit_defaults(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    s = load_settings()
    assert s.ai_daily_budget_usd == 5.0
    assert (
        s.rate_limit_uploads_per_hour,
        s.rate_limit_sketch_jobs_per_day,
        s.rate_limit_vector_jobs_per_hour,
        s.rate_limit_reads_per_minute,
    ) == (30, 5, 30, 120)


def test_budget_and_rate_limits_parse_from_env(env: Callable[..., None]) -> None:
    env(
        DATABASE_URL=DB,
        REDIS_URL=REDIS,
        AI_DAILY_BUDGET_USD="0.1",
        RATE_LIMIT_UPLOADS_PER_HOUR="1",
        RATE_LIMIT_SKETCH_JOBS_PER_DAY="2",
        RATE_LIMIT_VECTOR_JOBS_PER_HOUR="3",
        RATE_LIMIT_READS_PER_MINUTE="4",
        **BASE,
    )
    s = load_settings()
    assert s.ai_daily_budget_usd == 0.1
    assert (
        s.rate_limit_uploads_per_hour,
        s.rate_limit_sketch_jobs_per_day,
        s.rate_limit_vector_jobs_per_hour,
        s.rate_limit_reads_per_minute,
    ) == (1, 2, 3, 4)


@pytest.mark.parametrize(
    "name",
    [
        "RATE_LIMIT_UPLOADS_PER_HOUR",
        "RATE_LIMIT_SKETCH_JOBS_PER_DAY",
        "RATE_LIMIT_VECTOR_JOBS_PER_HOUR",
        "RATE_LIMIT_READS_PER_MINUTE",
    ],
)
def test_zero_rate_limit_is_rejected(env: Callable[..., None], name: str) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **{name: "0"}, **BASE)
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_negative_budget_is_rejected(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, AI_DAILY_BUDGET_USD="-1", **BASE)
    with pytest.raises(ConfigError, match="AI_DAILY_BUDGET_USD"):
        load_settings()


def test_negative_cost_is_rejected(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, AI_COST_PER_IMAGE_USD="-1", **BASE)
    with pytest.raises(ConfigError, match="AI_COST_PER_IMAGE_USD"):
        load_settings()


def test_celery_visibility_timeout_default_and_env(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    assert load_settings().celery_visibility_timeout_s == 360
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CELERY_VISIBILITY_TIMEOUT_S="5", **BASE)
    assert load_settings().celery_visibility_timeout_s == 5


def test_zero_celery_visibility_timeout_is_rejected(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CELERY_VISIBILITY_TIMEOUT_S="0", **BASE)
    with pytest.raises(ConfigError, match="CELERY_VISIBILITY_TIMEOUT_S"):
        load_settings()


def test_r2_public_endpoint_is_optional_and_validated(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    assert load_settings().r2_public_endpoint is None

    env(DATABASE_URL=DB, REDIS_URL=REDIS, R2_PUBLIC_ENDPOINT="http://localhost:9000", **BASE)
    assert load_settings().r2_public_endpoint == "http://localhost:9000"

    env(DATABASE_URL=DB, REDIS_URL=REDIS, R2_PUBLIC_ENDPOINT="localhost:9000", **BASE)
    with pytest.raises(ConfigError):
        load_settings()


def test_admin_api_key_defaults_to_none_and_empty_is_none(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    assert load_settings().admin_api_key is None
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ADMIN_API_KEY="  ", **BASE)
    assert load_settings().admin_api_key is None


def test_short_admin_api_key_is_allowed_outside_production_and_hidden_in_repr(
    env: Callable[..., None],
) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ADMIN_API_KEY="short-dev-key", **BASE)
    s = load_settings()
    assert s.admin_api_key is not None and s.admin_api_key.get_secret_value() == "short-dev-key"
    assert "short-dev-key" not in repr(s)


def test_production_requires_a_long_admin_api_key(env: Callable[..., None]) -> None:
    env(
        DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="false", ADMIN_API_KEY="x" * 31, **BASE
    )
    with pytest.raises(ConfigError, match="ADMIN_API_KEY must be at least 32 characters"):
        load_settings()
    env(
        DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="false", ADMIN_API_KEY="x" * 32, **BASE
    )
    assert load_settings().admin_api_key is not None


def test_production_without_an_admin_api_key_is_valid(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="false", **BASE)
    assert load_settings().admin_api_key is None
