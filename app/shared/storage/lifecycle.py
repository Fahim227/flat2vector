from __future__ import annotations

from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

LIFECYCLE_RULE_ID = "f2v-expire-backstop"  # prefix of the data rule ids; one rule per data prefix
BACKUP_RULE_ID = "f2v-expire-backups"
_NO_CONFIGURATION = "NoSuchLifecycleConfiguration"

# Everything the app writes lives under these prefixes. The expiry backstop is per prefix, not
# bucket-wide, so it can never touch the database dumps under backups/ (kept longer).
DATA_PREFIXES = ("uploads/", "results/", "sketches/")
BACKUP_PREFIX = "backups/"
DEFAULT_BACKUP_DAYS = 14


def _data_rule_id(prefix: str) -> str:
    return f"{LIFECYCLE_RULE_ID}-{prefix.rstrip('/')}"


def apply_expiry_rule(
    client: S3Client, bucket: str, *, days: int = 2, backup_days: int = DEFAULT_BACKUP_DAYS
) -> None:
    """Expire app data after ``days`` and dumps after ``backup_days``; replaces the bucket's rules."""
    if days < 1 or backup_days < 1:
        raise ValueError("days must be at least 1")
    rules = [
        {
            "ID": _data_rule_id(prefix),
            "Status": "Enabled",
            "Filter": {"Prefix": prefix},
            "Expiration": {"Days": days},
        }
        for prefix in DATA_PREFIXES
    ]
    rules.append(
        {
            "ID": BACKUP_RULE_ID,
            "Status": "Enabled",
            "Filter": {"Prefix": BACKUP_PREFIX},
            "Expiration": {"Days": backup_days},
        }
    )
    client.put_bucket_lifecycle_configuration(Bucket=bucket, LifecycleConfiguration={"Rules": rules})  # type: ignore[typeddict-item]


def _rules(client: S3Client, bucket: str) -> list[dict[str, object]]:
    try:
        config = client.get_bucket_lifecycle_configuration(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == _NO_CONFIGURATION:
            return []
        raise
    return [dict(rule) for rule in config.get("Rules", [])]


def _days(rule: dict[str, object]) -> int | None:
    expiration = rule.get("Expiration")
    days = expiration.get("Days") if isinstance(expiration, dict) else None
    return int(days) if days is not None else None


def read_expiry_days(client: S3Client, bucket: str) -> int | None:
    """The expiry in days of our data rules, or None when the bucket has none."""
    for rule in _rules(client, bucket):
        if str(rule.get("ID", "")).startswith(LIFECYCLE_RULE_ID):
            return _days(rule)
    return None


def read_backup_days(client: S3Client, bucket: str) -> int | None:
    """The retention in days of the backups/ rule, or None when the bucket has none."""
    for rule in _rules(client, bucket):
        if rule.get("ID") == BACKUP_RULE_ID:
            return _days(rule)
    return None
