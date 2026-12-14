import importlib.util
from pathlib import Path
from typing import Any

import pytest

from app.shared.storage.lifecycle import LIFECYCLE_RULE_ID, apply_expiry_rule

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "apply_lifecycle.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("apply_lifecycle", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StubClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def put_bucket_lifecycle_configuration(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def test_local_backend_does_nothing(
    env: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env(
        DATABASE_URL="postgresql+asyncpg://u:p@h/d",
        REDIS_URL="redis://h:6379/0",
        STORAGE_BACKEND="local",
        IP_HASH_SECRET="x" * 32,
    )
    module = _load()

    def boom(*a: Any, **k: Any) -> None:
        raise AssertionError("no client expected")

    monkeypatch.setattr(module, "create_s3_client", boom)
    assert module.main([]) == 0
    assert "STORAGE_BACKEND=local" in capsys.readouterr().out


def test_r2_backend_applies_the_rule(
    env: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env(
        DATABASE_URL="postgresql+asyncpg://u:p@h/d",
        REDIS_URL="redis://h:6379/0",
        STORAGE_BACKEND="r2",
        R2_ENDPOINT="http://minio:9000",
        R2_BUCKET="bkt",
        R2_ACCESS_KEY_ID="a",
        R2_SECRET_ACCESS_KEY="b",
        IP_HASH_SECRET="x" * 32,
    )
    module = _load()
    client = StubClient()
    monkeypatch.setattr(module, "create_s3_client", lambda *a, **k: client)
    assert module.main(["--days", "3"]) == 0
    assert client.calls == [
        {
            "Bucket": "bkt",
            "LifecycleConfiguration": {
                "Rules": [
                    {
                        "ID": LIFECYCLE_RULE_ID,
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "Expiration": {"Days": 3},
                    }
                ]
            },
        }
    ]
    assert "delete objects after 3 days" in capsys.readouterr().out


def test_zero_days_is_refused() -> None:
    with pytest.raises(ValueError):
        apply_expiry_rule(StubClient(), "b", days=0)  # type: ignore[arg-type]
