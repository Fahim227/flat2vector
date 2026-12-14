import importlib.util
from pathlib import Path
from typing import Any

import pytest

from app.shared.storage.lifecycle import apply_expiry_rule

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
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["Bucket"] == "bkt"
    rules = {r["Filter"]["Prefix"]: r for r in call["LifecycleConfiguration"]["Rules"]}
    # app data expires after --days, the dumps under backups/ after --backup-days; no bucket-wide rule
    assert set(rules) == {"uploads/", "results/", "sketches/", "backups/"}
    assert {p: r["Expiration"]["Days"] for p, r in rules.items()} == {
        "uploads/": 3,
        "results/": 3,
        "sketches/": 3,
        "backups/": 14,
    }
    assert all(r["Status"] == "Enabled" for r in rules.values())
    assert len({r["ID"] for r in rules.values()}) == 4
    out = capsys.readouterr().out
    assert "after 3 days" in out
    assert "backups/ objects after 14 days" in out


def test_zero_days_is_refused() -> None:
    with pytest.raises(ValueError):
        apply_expiry_rule(StubClient(), "b", days=0)  # type: ignore[arg-type]


def test_zero_backup_days_is_refused() -> None:
    with pytest.raises(ValueError):
        apply_expiry_rule(StubClient(), "b", backup_days=0)  # type: ignore[arg-type]


def test_data_prefixes_cover_every_key_layout_and_exclude_backups() -> None:
    from app.features.maintenance.domain import job_prefixes, upload_prefix
    from app.shared.storage.lifecycle import BACKUP_PREFIX, DATA_PREFIXES

    keys = [*job_prefixes("job_x"), upload_prefix("upl_x")]
    assert all(any(k.startswith(p) for p in DATA_PREFIXES) for k in keys)
    assert not any(BACKUP_PREFIX.startswith(p) or p.startswith(BACKUP_PREFIX) for p in DATA_PREFIXES)
