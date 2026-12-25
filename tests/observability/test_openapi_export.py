import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "export_openapi.py"
SCHEMA = ROOT / "docs" / "openapi.json"


def test_committed_openapi_json_matches_the_app() -> None:
    """Fails when an endpoint, field or error changed without `make openapi`."""
    result = subprocess.run([sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_the_schema_lists_the_public_endpoints_and_no_metrics() -> None:
    schema = json.loads(SCHEMA.read_text())
    assert schema["info"]["title"] == "Flat to Vector API"
    assert len(schema["paths"]) == 13
    assert "/metrics" not in schema["paths"]
    assert "/v1/jobs/{job_id}/cancel" in schema["paths"]
    assert "/v1/jobs" in schema["paths"]


def test_check_fails_on_a_stale_file(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import importlib.util

    spec = importlib.util.spec_from_file_location("export_openapi", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stale = tmp_path / "openapi.json"
    stale.write_text("{}\n")
    monkeypatch.setattr(module, "OUTPUT", stale)
    assert module.main(["--check"]) == 1
    assert module.main([]) == 0  # rewrites it
    assert module.main(["--check"]) == 0
