import asyncio
import os
from pathlib import Path

from app.shared.ports import ObjectNotFound, validate_prefix


class LocalStorage:
    """Filesystem-backed ObjectStorage and UrlSigner (shared across processes on one host)."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    def _path(self, key: str) -> Path:
        root = self._root.resolve()
        path = (root / key).resolve()
        if key == "" or not path.is_relative_to(root) or path == root:
            raise ValueError("invalid key")
        return path

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        await asyncio.to_thread(self._write, path, data)

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    async def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise ObjectNotFound(key) from exc

    async def delete_prefix(self, prefix: str) -> int:
        validate_prefix(prefix)
        return await asyncio.to_thread(self._delete_prefix, prefix)

    def _delete_prefix(self, prefix: str) -> int:
        root = self._root.resolve()
        count = 0
        touched: set[Path] = set()
        for path in list(root.rglob("*")):
            try:
                if not path.is_file() or not path.relative_to(root).as_posix().startswith(prefix):
                    continue
                path.unlink()
            except FileNotFoundError:
                continue
            count += 1
            touched.add(path.parent)
        for directory in sorted(touched, key=lambda d: len(d.parts), reverse=True):
            current = directory
            while current != root and current.is_relative_to(root):
                try:
                    current.rmdir()
                except OSError:  # not empty, or already gone
                    break
                current = current.parent
        return count

    def signed_url(self, key: str, ttl_seconds: int = 900, *, download_name: str | None = None) -> str:
        return self._path(key).as_uri()
