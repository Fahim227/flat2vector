from collections.abc import Callable

import pytest

from app.shared.config import ConfigError, get_settings, load_settings

DB = "postgresql+asyncpg://u:p@h:5432/d"
REDIS = "redis://h:6379/0"
R2 = {
    "R2_ENDPOINT": "http://m:9000",
    "R2_BUCKET": "b",
    "R2_ACCESS_KEY_ID": "k",
    "R2_SECRET_ACCESS_KEY": "topsecret",
}


def test_loads_all_vars_from_env(env: Callable[..., None]) -> None:
    env(
        DATABASE_URL=DB,
        REDIS_URL=REDIS,
        STORAGE_BACKEND="r2",
        CORS_ORIGINS="https://a.test",
        ENV="production",
        LOG_LEVEL="DEBUG",
        **R2,
    )
    s = load_settings()
    assert (s.database_url, s.redis_url, s.log_level, s.env) == (DB, REDIS, "DEBUG", "production")
    assert s.storage_backend == "r2"
    assert (s.r2_endpoint, s.r2_bucket, s.r2_access_key_id) == ("http://m:9000", "b", "k")
    assert s.r2_secret_access_key is not None
    assert s.r2_secret_access_key.get_secret_value() == "topsecret"
    assert s.cors_origins == ["https://a.test"]


def test_defaults(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **R2)
    s = load_settings()
    assert s.storage_backend == "r2"
    assert s.env == "dev"
    assert s.log_level == "INFO"
    assert s.cors_origins == []


def test_missing_database_url_names_variable(env: Callable[..., None]) -> None:
    env(REDIS_URL=REDIS, **R2)
    with pytest.raises(ConfigError, match="Missing required environment variable DATABASE_URL"):
        load_settings()


def test_missing_redis_url_names_variable(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, **R2)
    with pytest.raises(ConfigError, match="Missing required environment variable REDIS_URL"):
        load_settings()


def test_empty_value_is_rejected_with_variable_name(env: Callable[..., None]) -> None:
    env(DATABASE_URL="", REDIS_URL=REDIS, **R2)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "DATABASE_URL" in str(exc.value)
    assert "empty" in str(exc.value)


def test_wrong_database_scheme(env: Callable[..., None]) -> None:
    env(DATABASE_URL="postgresql://u:p@h/d", REDIS_URL=REDIS, **R2)
    with pytest.raises(ConfigError, match="Invalid environment variable DATABASE_URL"):
        load_settings()


def test_wrong_redis_scheme(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL="http://h", **R2)
    with pytest.raises(ConfigError, match="Invalid environment variable REDIS_URL"):
        load_settings()


def test_both_urls_missing_gives_two_lines(env: Callable[..., None]) -> None:
    env(**R2)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    lines = str(exc.value).splitlines()
    assert len(lines) == 2
    assert any("DATABASE_URL" in ln for ln in lines)
    assert any("REDIS_URL" in ln for ln in lines)


def test_r2_requires_bucket(env: Callable[..., None]) -> None:
    r2 = {k: v for k, v in R2.items() if k != "R2_BUCKET"}
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **r2)
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert str(exc.value) == (
        "Missing required environment variable R2_BUCKET (required when STORAGE_BACKEND=r2)"
    )


def test_local_backend_needs_no_r2_vars(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, STORAGE_BACKEND="local")
    assert load_settings().storage_backend == "local"


def test_cors_origins_comma_separated(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CORS_ORIGINS="https://a.test, https://b.test", **R2)
    assert load_settings().cors_origins == ["https://a.test", "https://b.test"]


def test_cors_origins_empty_string(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CORS_ORIGINS="", **R2)
    assert load_settings().cors_origins == []


def test_secret_not_in_repr(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **R2)
    assert "topsecret" not in repr(load_settings())


def test_get_settings_is_cached(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **R2)
    assert get_settings() is get_settings()
