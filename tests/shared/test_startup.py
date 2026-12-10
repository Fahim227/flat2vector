import os
import subprocess
import sys
from pathlib import Path

from tests.conftest import ENV_VARS

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_create_app_exits_naming_missing_variable() -> None:
    env = {k: v for k, v in os.environ.items() if k not in ENV_VARS}
    env["REDIS_URL"] = "redis://localhost:6379/0"
    proc = subprocess.run(
        [sys.executable, "-c", "from app.main import create_app; create_app()"],
        env=env,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert "DATABASE_URL" in proc.stderr
