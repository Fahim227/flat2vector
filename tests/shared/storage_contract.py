"""Shared behavioural contract for ObjectStorage + UrlSigner adapters. Not a test module."""

import pytest

from app.shared.ports import ObjectNotFound, ObjectStorage, UrlSigner


async def check_storage_contract(storage: ObjectStorage, signer: UrlSigner) -> None:
    await storage.put("contract/a/one.bin", b"hello", "application/octet-stream")
    assert await storage.get("contract/a/one.bin") == b"hello"

    await storage.put("contract/a/one.bin", b"overwritten", "application/octet-stream")
    assert await storage.get("contract/a/one.bin") == b"overwritten"

    with pytest.raises(ObjectNotFound):
        await storage.get("contract/a/missing.bin")

    url = signer.signed_url("contract/a/one.bin")
    assert isinstance(url, str)
    assert url != ""


async def check_delete_prefix_contract(storage: ObjectStorage) -> None:
    for key in (
        "contract/d/1.bin",
        "contract/d/2.bin",
        "contract/d/sub/3.bin",
        "contract/dx/keep.bin",
        "contract/e/keep.bin",
    ):
        await storage.put(key, b"x", "application/octet-stream")

    assert await storage.delete_prefix("contract/d/") == 3
    for key in ("contract/d/1.bin", "contract/d/2.bin", "contract/d/sub/3.bin"):
        with pytest.raises(ObjectNotFound):
            await storage.get(key)
    assert await storage.get("contract/dx/keep.bin") == b"x"
    assert await storage.get("contract/e/keep.bin") == b"x"

    assert await storage.delete_prefix("contract/d/") == 0

    assert await storage.delete_prefix("contract/e/keep.bin") == 1
    with pytest.raises(ObjectNotFound):
        await storage.get("contract/e/keep.bin")

    for bad in ("", "../x", "/x", "a/../x"):
        with pytest.raises(ValueError, match="invalid prefix"):
            await storage.delete_prefix(bad)
