from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from celery import Celery
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


class DatabaseCheck:
    name = "database"

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def check(self) -> bool:
        async with self._engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True


class RedisCheck:
    name = "redis"

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def check(self) -> bool:
        return bool(await self._client.ping())


class StorageCheck:
    name = "storage"

    def __init__(self, client: S3Client, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    async def check(self) -> bool:
        await asyncio.to_thread(self._client.head_bucket, Bucket=self._bucket)
        return True


class WorkerCheck:
    name = "worker"

    def __init__(self, celery: Celery, task_name: str, queue: str, timeout_s: float) -> None:
        self._celery = celery
        self._task_name = task_name
        self._queue = queue
        self._timeout_s = timeout_s
        # Celery's Redis result consumer is not safe for concurrent get() from several threads.
        self._lock = threading.Lock()

    async def check(self) -> bool:
        return await asyncio.to_thread(self._round_trip)

    def _round_trip(self) -> bool:
        with self._lock:
            result = self._celery.send_task(
                self._task_name, queue=self._queue, expires=self._timeout_s, retry=False
            )
            try:
                return bool(result.get(timeout=self._timeout_s) == "pong")
            finally:
                result.forget()


class LocalStorageCheck:
    name = "storage"

    def __init__(self, root: Path) -> None:
        self._root = root

    async def check(self) -> bool:
        return await asyncio.to_thread(lambda: self._root.is_dir() and os.access(self._root, os.W_OK))
