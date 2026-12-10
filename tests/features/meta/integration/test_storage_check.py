from collections.abc import Iterator

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError
from testcontainers.community.minio import MinioContainer

from app.features.meta.adapters.checks import StorageCheck
from app.shared.config import Settings
from app.shared.storage.client import create_s3_client
from tests.conftest import TEST_IP_SECRET

pytestmark = pytest.mark.integration

# MinIO build pinned by digest (docker-compose.yml uses the same reference).
MINIO_IMAGE = (
    "cgr.dev/chainguard/minio@sha256:f0c756e741c11dc1f85618403c28c39915cd5618ce41437aac80dfdfc4579d6d"
)
ACCESS_KEY = "minioadmin"
SECRET_KEY = "minioadmin"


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
        r2_bucket="checks",
        r2_access_key_id=ACCESS_KEY,
        r2_secret_access_key=SECRET_KEY,  # type: ignore[arg-type]
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


async def test_storage_check_up_then_missing_bucket_raises(endpoint: str) -> None:
    admin = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    admin.create_bucket(Bucket="checks")
    client = create_s3_client(_settings(endpoint))
    try:
        assert await StorageCheck(client, "checks").check() is True
        with pytest.raises(ClientError):
            await StorageCheck(client, "does-not-exist").check()
    finally:
        client.close()
        admin.close()
