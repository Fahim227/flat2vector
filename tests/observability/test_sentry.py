from typing import Any

import pytest
from pydantic import SecretStr

from app.shared import sentry
from app.shared.config import Settings


def test_no_dsn_is_a_no_op(test_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sentry.sentry_sdk, "init", lambda **kw: pytest.fail("init must not be called"))
    assert sentry.init_sentry(test_settings) is False


def test_a_dsn_starts_sentry_with_the_environment(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(sentry.sentry_sdk, "init", lambda **kw: calls.append(kw))
    settings = test_settings.model_copy(
        update={"sentry_dsn": SecretStr("https://key@o1.ingest.sentry.io/1"), "env": "production"}
    )
    assert sentry.init_sentry(settings) is True
    assert calls == [{"dsn": "https://key@o1.ingest.sentry.io/1", "environment": "production"}]


def test_sentry_really_initialises_and_captures_nothing_to_the_network() -> None:
    """A syntactically valid DSN with the real SDK: init accepts our arguments (SDK 3.x)."""
    import sentry_sdk

    settings = Settings(
        database_url="postgresql+asyncpg://u:p@h/d",
        redis_url="redis://h:6379/0",
        storage_backend="local",
        ip_hash_secret="x" * 32,  # type: ignore[arg-type]
        sentry_dsn="https://key@o1.ingest.sentry.io/1",  # type: ignore[arg-type]
    )
    try:
        assert sentry.init_sentry(settings) is True
        assert sentry_sdk.get_client().is_active()
    finally:
        sentry_sdk.get_global_scope().set_client(None)
