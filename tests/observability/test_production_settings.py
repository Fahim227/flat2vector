from collections.abc import Callable

import pytest

from app.shared.config import ConfigError, load_settings
from tests.shared.test_config import BASE, DB, REDIS


def test_production_refuses_a_wildcard_cors_origin(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, ENV="production", AI_ENABLED="false", CORS_ORIGINS="*", **BASE)
    with pytest.raises(ConfigError, match="explicit origins"):
        load_settings()


def test_dev_may_use_a_wildcard_and_production_an_explicit_origin(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, CORS_ORIGINS="*", **BASE)
    assert load_settings().cors_origins == ["*"]
    env(
        DATABASE_URL=DB,
        REDIS_URL=REDIS,
        ENV="production",
        AI_ENABLED="false",
        CORS_ORIGINS="https://app.example.com",
        **BASE,
    )
    assert load_settings().cors_origins == ["https://app.example.com"]


def test_sentry_dsn_and_metrics_port(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, **BASE)
    settings = load_settings()
    assert settings.sentry_dsn is None
    assert settings.metrics_port == 9100
    env(DATABASE_URL=DB, REDIS_URL=REDIS, SENTRY_DSN="   ", METRICS_PORT="9200", **BASE)
    settings = load_settings()
    assert settings.sentry_dsn is None  # blank = off
    assert settings.metrics_port == 9200
    env(DATABASE_URL=DB, REDIS_URL=REDIS, SENTRY_DSN="https://key@o1.ingest.sentry.io/1", **BASE)
    assert "key@" not in repr(load_settings())  # a secret: never in repr/logs


def test_metrics_port_must_be_a_valid_port(env: Callable[..., None]) -> None:
    env(DATABASE_URL=DB, REDIS_URL=REDIS, METRICS_PORT="70000", **BASE)
    with pytest.raises(ConfigError, match="METRICS_PORT"):
        load_settings()
