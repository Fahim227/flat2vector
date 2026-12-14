from pathlib import Path

import pytest

from app.shared.storage.local import LocalStorage
from tests.shared.storage_contract import check_delete_prefix_contract, check_storage_contract


def _tmp_files(root: Path) -> list[Path]:
    return list(root.rglob("*.tmp"))


async def test_satisfies_storage_contract(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    await check_storage_contract(storage, storage)


async def test_nested_keys_and_no_tmp_left(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    await storage.put("uploads/upl_x/original.jpg", b"x", "image/jpeg")
    assert (tmp_path / "uploads" / "upl_x" / "original.jpg").read_bytes() == b"x"
    assert not _tmp_files(tmp_path)


@pytest.mark.parametrize("key", ["../x", "/abs", "", "a/../../x", "."])
async def test_invalid_keys_are_refused(tmp_path: Path, key: str) -> None:
    storage = LocalStorage(tmp_path / "root")
    with pytest.raises(ValueError, match="invalid key"):
        await storage.put(key, b"x", "text/plain")
    with pytest.raises(ValueError, match="invalid key"):
        await storage.get(key)
    with pytest.raises(ValueError, match="invalid key"):
        storage.signed_url(key)


def test_signed_url_is_file_uri(tmp_path: Path) -> None:
    assert LocalStorage(tmp_path).signed_url("a/b.webp").startswith("file://")


def test_root_created_on_init(tmp_path: Path) -> None:
    root = tmp_path / "deep" / "root"
    storage = LocalStorage(root)
    assert root.is_dir()
    assert storage.root == root


async def test_satisfies_delete_prefix_contract(tmp_path: Path) -> None:
    await check_delete_prefix_contract(LocalStorage(tmp_path))


async def test_delete_prefix_removes_emptied_directories_but_keeps_the_root(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path / "root")
    await storage.put("results/job_1/vector.svg", b"x", "image/svg+xml")
    await storage.put("results/job_2/vector.svg", b"x", "image/svg+xml")
    assert await storage.delete_prefix("results/job_1/") == 1
    assert not (tmp_path / "root" / "results" / "job_1").exists()
    assert (tmp_path / "root" / "results" / "job_2" / "vector.svg").exists()
    assert await storage.delete_prefix("results/job_2/") == 1
    assert not (tmp_path / "root" / "results").exists()
    assert (tmp_path / "root").is_dir()
