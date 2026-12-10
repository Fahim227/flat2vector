from pathlib import Path
from typing import Any, cast

import pytest

from app.features.meta.adapters.checks import LocalStorageCheck, StorageCheck


class _StubS3:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {}


async def test_storage_check_calls_head_bucket() -> None:
    stub = _StubS3()
    assert await StorageCheck(cast(Any, stub), "b").check() is True
    assert stub.calls == [{"Bucket": "b"}]


async def test_storage_check_propagates_error() -> None:
    stub = _StubS3(RuntimeError("no bucket"))
    with pytest.raises(RuntimeError, match="no bucket"):
        await StorageCheck(cast(Any, stub), "b").check()


async def test_local_storage_check_up_for_writable_directory(tmp_path: Path) -> None:
    check = LocalStorageCheck(tmp_path)
    assert check.name == "storage"
    assert await check.check() is True


async def test_local_storage_check_down_for_missing_path(tmp_path: Path) -> None:
    assert await LocalStorageCheck(tmp_path / "missing").check() is False
