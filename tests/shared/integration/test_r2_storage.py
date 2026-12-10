import asyncio
import urllib.request
from collections.abc import Iterator

import boto3
import pytest
from botocore.config import Config
from testcontainers.community.minio import MinioContainer

from app.shared.config import Settings
from app.shared.storage.client import create_s3_client
from app.shared.storage.r2 import R2Storage
from tests.conftest import TEST_IP_SECRET
from tests.shared.storage_contract import check_storage_contract

pytestmark = pytest.mark.integration

# MinIO build pinned by digest (docker-compose.yml uses the same reference).
MINIO_IMAGE = (
    "cgr.dev/chainguard/minio@sha256:f0c756e741c11dc1f85618403c28c39915cd5618ce41437aac80dfdfc4579d6d"
)
ACCESS_KEY = "minioadmin"
SECRET_KEY = "minioadmin"
BUCKET = "r2-storage"


@pytest.fixture(scope="module")
def endpoint() -> Iterator[str]:
    container = MinioContainer(image=MINIO_IMAGE, access_key=ACCESS_KEY, secret_key=SECRET_KEY)
    container.with_env("MINIO_ROOT_USER", ACCESS_KEY)
    container.with_env("MINIO_ROOT_PASSWORD", SECRET_KEY)
    with container:
        cfg = container.get_config()
        yield f"http://{cfg['endpoint']}"


def _settings(endpoint: str) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
        r2_endpoint=endpoint,
        r2_bucket=BUCKET,
        r2_access_key_id=ACCESS_KEY,
        r2_secret_access_key=SECRET_KEY,  # type: ignore[arg-type]
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


@pytest.fixture(scope="module")
def storage(endpoint: str) -> Iterator[R2Storage]:
    admin = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    admin.create_bucket(Bucket=BUCKET)
    client = create_s3_client(_settings(endpoint), read_timeout=30, max_attempts=3)
    yield R2Storage(client, BUCKET)
    client.close()
    admin.close()


async def test_satisfies_storage_contract(storage: R2Storage) -> None:
    await check_storage_contract(storage, storage)


async def test_put_sets_content_type(storage: R2Storage, endpoint: str) -> None:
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
