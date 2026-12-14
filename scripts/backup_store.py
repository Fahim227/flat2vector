"""Database dumps in the bucket's backups/ prefix (R2 in production, MinIO locally).

    backup_store.py upload NAME < dump      store stdin as backups/NAME
    backup_store.py list                    NAME, size and age of every dump
    backup_store.py download NAME > dump    write backups/NAME to stdout

NAME looks like flat2vector-2026-12-14T0300Z.dump. Retention is the bucket lifecycle rule on backups/
(14 days, scripts/apply_lifecycle.py), not this script.
"""

import argparse
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.shared.config import get_settings
from app.shared.storage.client import create_s3_client
from app.shared.storage.lifecycle import BACKUP_PREFIX

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.dump$")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    for command in ("upload", "download"):
        sub.add_parser(command).add_argument("name")
    args = parser.parse_args(argv)

    settings = get_settings()
    if settings.storage_backend != "r2" or settings.r2_bucket is None:
        print("STORAGE_BACKEND must be r2 to store backups", file=sys.stderr)
        return 1
    client = create_s3_client(settings, read_timeout=60, max_attempts=3)
    bucket = settings.r2_bucket

    if args.command == "list":
        now = datetime.now(UTC)
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=BACKUP_PREFIX)
        for page in pages:
            for obj in page.get("Contents", []):
                age = now - obj["LastModified"]
                name = obj["Key"].removeprefix(BACKUP_PREFIX)
                print(f"{name}\t{obj['Size']} bytes\t{age.total_seconds() / 3600:.1f} h old")
        return 0

    if not NAME_RE.fullmatch(args.name):
        print("NAME must match " + NAME_RE.pattern, file=sys.stderr)
        return 2
    key = BACKUP_PREFIX + args.name
    if args.command == "upload":
        client.upload_fileobj(sys.stdin.buffer, bucket, key)
        size = client.head_object(Bucket=bucket, Key=key)["ContentLength"]
        if size == 0:
            client.delete_object(Bucket=bucket, Key=key)
            print("refusing an empty backup", file=sys.stderr)
            return 1
        print(f"stored {key} ({size} bytes)", file=sys.stderr)
        return 0
    client.download_fileobj(bucket, key, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
