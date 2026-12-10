from typing import Any, cast

import pytest

from app.features.meta.adapters.checks import AlwaysUpCheck, StorageCheck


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


async def test_always_up_check() -> None:
    check = AlwaysUpCheck("storage")
    assert check.name == "storage"
    assert await check.check() is True
