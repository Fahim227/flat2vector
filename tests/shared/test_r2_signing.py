import boto3
from botocore.config import Config

from app.shared.storage.r2 import R2Storage


def _client(endpoint: str):  # type: ignore[no-untyped-def]
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id="k",
        aws_secret_access_key="s",
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def test_signed_url_uses_the_signing_client_host() -> None:
    storage = R2Storage(
        _client("http://minio:9000"), "bucket", signing_client=_client("http://203.0.113.7:9000")
    )

    url = storage.signed_url("results/job_1/vector.svg", download_name="job_1.svg")

    assert url.startswith("http://203.0.113.7:9000/bucket/results/job_1/vector.svg?")
    assert "minio" not in url
    assert "X-Amz-Signature=" in url
    assert "response-content-disposition=attachment" in url


def test_signed_url_falls_back_to_the_storage_client() -> None:
    storage = R2Storage(_client("http://minio:9000"), "bucket")

    assert storage.signed_url("a/b.png").startswith("http://minio:9000/bucket/a/b.png?")
