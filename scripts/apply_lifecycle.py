"""Apply the R2/S3 expiry backstop rule to the configured bucket (run once per bucket)."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.shared.config import get_settings
from app.shared.storage.client import create_s3_client
from app.shared.storage.lifecycle import LIFECYCLE_RULE_ID, apply_expiry_rule


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=2, help="delete objects older than this many days")
    args = parser.parse_args(argv)
    settings = get_settings()
    if settings.storage_backend == "local":
        print("STORAGE_BACKEND=local: no bucket lifecycle to apply")
        return 0
    assert settings.r2_bucket is not None  # enforced by Settings for r2
    client = create_s3_client(settings, read_timeout=10, max_attempts=3)
    apply_expiry_rule(client, settings.r2_bucket, days=args.days)
    print(
        f"Lifecycle rule {LIFECYCLE_RULE_ID} on {settings.r2_bucket}: delete objects after {args.days} days"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
