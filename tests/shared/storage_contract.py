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
