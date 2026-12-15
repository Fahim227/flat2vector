from __future__ import annotations

from typing import TYPE_CHECKING

import boto3
from botocore.config import Config

from app.shared.config import Settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


def create_s3_client(
    settings: Settings,
    *,
    read_timeout: float = 2.0,
    max_attempts: int = 1,
    endpoint_url: str | None = None,
) -> S3Client:
    if (
        settings.r2_endpoint is None
        or settings.r2_access_key_id is None
        or settings.r2_secret_access_key is None
    ):
        raise ValueError("R2_ENDPOINT, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required")
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or settings.r2_endpoint,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key.get_secret_value(),
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=1,
            read_timeout=read_timeout,
            retries={"max_attempts": max_attempts, "mode": "standard"},
        ),
    )
