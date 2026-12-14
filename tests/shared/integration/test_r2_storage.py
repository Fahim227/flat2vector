import asyncio
import urllib.request
from collections.abc import Iterator

import boto3
import pytest
from botocore.config import Config

from app.shared.config import Settings
from app.shared.storage.client import create_s3_client
from app.shared.storage.lifecycle import (
    BACKUP_RULE_ID,
    LIFECYCLE_RULE_ID,
    apply_expiry_rule,
    read_backup_days,
    read_expiry_days,
)
from app.shared.storage.r2 import R2Storage
from tests.conftest import MINIO_ACCESS_KEY, MINIO_SECRET_KEY, TEST_IP_SECRET
from tests.shared.storage_contract import check_delete_prefix_contract, check_storage_contract

pytestmark = pytest.mark.integration

BUCKET = "r2-storage"


def _settings(minio_endpoint: str) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
        r2_endpoint=minio_endpoint,
        r2_bucket=BUCKET,
        r2_access_key_id=MINIO_ACCESS_KEY,
        r2_secret_access_key=MINIO_SECRET_KEY,  # type: ignore[arg-type]
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


@pytest.fixture(scope="module")
def storage(minio_endpoint: str) -> Iterator[R2Storage]:
    admin = boto3.client(
        "s3",
        endpoint_url=minio_endpoint,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    admin.create_bucket(Bucket=BUCKET)
    client = create_s3_client(_settings(minio_endpoint), read_timeout=30, max_attempts=3)
    yield R2Storage(client, BUCKET)
    client.close()
    admin.close()


async def test_satisfies_storage_contract(storage: R2Storage) -> None:
    await check_storage_contract(storage, storage)


async def test_put_sets_content_type(storage: R2Storage, minio_endpoint: str) -> None:
    await storage.put("ct/preview.webp", b"RIFFxxxxWEBP", "image/webp")
    head = storage._client.head_object(Bucket=BUCKET, Key="ct/preview.webp")
    assert head["ContentType"] == "image/webp"


def _fetch(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=10) as response:
        return response.status, response.read()


async def test_signed_url_fetches_same_bytes(storage: R2Storage) -> None:
    await storage.put("signed/a.bin", b"payload-123", "application/octet-stream")
    url = storage.signed_url("signed/a.bin", ttl_seconds=60)
    assert await asyncio.to_thread(_fetch, url) == (200, b"payload-123")


async def test_download_name_sets_content_disposition(storage: R2Storage) -> None:
    await storage.put("dl/vector.svg", b"<svg/>", "image/svg+xml")
    url = storage.signed_url("dl/vector.svg", ttl_seconds=60, download_name="job_abc.svg")

    def fetch_headers() -> tuple[str | None, str | None]:
        with urllib.request.urlopen(url, timeout=10) as response:
            return response.headers["Content-Disposition"], response.headers["Content-Type"]

    disposition, content_type = await asyncio.to_thread(fetch_headers)
    assert disposition == 'attachment; filename="job_abc.svg"'
    assert content_type == "image/svg+xml"


async def test_satisfies_delete_prefix_contract(storage: R2Storage) -> None:
    await check_delete_prefix_contract(storage)


async def test_delete_prefix_pages_through_more_than_a_thousand_keys(storage: R2Storage) -> None:
    for i in range(1005):
        storage._client.put_object(Bucket=BUCKET, Key=f"many/{i:04d}", Body=b"x")
    assert await storage.delete_prefix("many/") == 1005
    assert await storage.delete_prefix("many/") == 0


def test_lifecycle_rule_roundtrip(storage: R2Storage) -> None:
    client = storage._client
    assert read_expiry_days(client, BUCKET) is None  # fresh bucket
    apply_expiry_rule(client, BUCKET)
    assert read_expiry_days(client, BUCKET) == 2
    apply_expiry_rule(client, BUCKET)  # applying twice is fine
    assert read_expiry_days(client, BUCKET) == 2
    apply_expiry_rule(client, BUCKET, days=3)
    assert read_expiry_days(client, BUCKET) == 3
    rules = client.get_bucket_lifecycle_configuration(Bucket=BUCKET)["Rules"]
    ids = [r["ID"] for r in rules]
    assert [i for i in ids if i.startswith(LIFECYCLE_RULE_ID)] == [
        f"{LIFECYCLE_RULE_ID}-uploads",
        f"{LIFECYCLE_RULE_ID}-results",
        f"{LIFECYCLE_RULE_ID}-sketches",
    ]
    assert BACKUP_RULE_ID in ids
    assert read_backup_days(client, BUCKET) == 14
    assert not any(r["Filter"]["Prefix"] == "" for r in rules)  # nothing bucket-wide
