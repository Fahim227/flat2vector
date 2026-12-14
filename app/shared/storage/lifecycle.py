from __future__ import annotations

from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

LIFECYCLE_RULE_ID = "f2v-expire-backstop"
_NO_CONFIGURATION = "NoSuchLifecycleConfiguration"


def apply_expiry_rule(client: S3Client, bucket: str, *, days: int = 2) -> None:
    """Make the bucket delete every object older than ``days``; replaces its lifecycle configuration."""
    if days < 1:
        raise ValueError("days must be at least 1")
    client.put_bucket_lifecycle_configuration(
        Bucket=bucket,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": LIFECYCLE_RULE_ID,
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "Expiration": {"Days": days},
                }
            ]
        },
    )


def read_expiry_days(client: S3Client, bucket: str) -> int | None:
    """The expiry in days of our rule, or None when the bucket has no such rule."""
    try:
        config = client.get_bucket_lifecycle_configuration(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == _NO_CONFIGURATION:
            return None
        raise
    for rule in config.get("Rules", []):
        if rule.get("ID") == LIFECYCLE_RULE_ID:
            days = rule.get("Expiration", {}).get("Days")
            return int(days) if days is not None else None
    return None
