import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

from app.features.meta.adapters.checks import StorageCheck
from app.shared.config import Settings
from app.shared.storage.client import create_s3_client
from tests.conftest import MINIO_ACCESS_KEY, MINIO_SECRET_KEY, TEST_IP_SECRET

pytestmark = pytest.mark.integration


def _settings(minio_endpoint: str) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
        r2_endpoint=minio_endpoint,
        r2_bucket="checks",
        r2_access_key_id=MINIO_ACCESS_KEY,
        r2_secret_access_key=MINIO_SECRET_KEY,  # type: ignore[arg-type]
        ip_hash_secret=TEST_IP_SECRET,  # type: ignore[arg-type]
    )


async def test_storage_check_up_then_missing_bucket_raises(minio_endpoint: str) -> None:
    admin = boto3.client(
        "s3",
        endpoint_url=minio_endpoint,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    admin.create_bucket(Bucket="checks")
    client = create_s3_client(_settings(minio_endpoint))
    try:
        assert await StorageCheck(client, "checks").check() is True
        with pytest.raises(ClientError):
            await StorageCheck(client, "does-not-exist").check()
    finally:
        client.close()
        admin.close()
