"""Write the API's OpenAPI schema (docs/openapi.json), the input for the web app's TypeScript client.

    uv run python scripts/export_openapi.py            # rewrite docs/openapi.json
    uv run python scripts/export_openapi.py --check    # exit 1 when the file is out of date

It builds the app with placeholder settings and never connects to anything.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import create_app
from app.shared.config import Settings

OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"


def render() -> str:
    settings = Settings(
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost:6379/0",
        storage_backend="local",
        ip_hash_secret="x" * 32,
        env="test",
    )
    return json.dumps(create_app(settings).openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="fail instead of writing when out of date")
    args = parser.parse_args(argv)
    text = render()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text() != text:
            print("docs/openapi.json is out of date: run `make openapi`", file=sys.stderr)
            return 1
        return 0
    OUTPUT.write_text(text)
    print(f"wrote {OUTPUT.relative_to(OUTPUT.parents[1])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
