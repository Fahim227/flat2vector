"""The multiprocess /metrics server, exercised for real with child processes and an HTTP scrape."""

import os
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request
from pathlib import Path

import pytest

from app import metrics_server

CHILD = textwrap.dedent(
    """
    import sys, time
    from datetime import UTC, datetime, timedelta
    from app.features.jobs.adapters.prometheus_metrics import PrometheusJobMetrics
    from app.features.jobs.domain import Job, JobType
    from app.features.jobs.state_machine import JobStatus

    job = Job.new(
        id="job_" + "1" * 22, type=JobType(sys.argv[1]), upload_id="u", params={}, client_ip_hash="h",
        now=datetime(2026, 1, 1, tzinfo=UTC), ttl=timedelta(hours=1),
    )
    job.status = JobStatus(sys.argv[2])
    job.started_at = datetime(2026, 1, 1, tzinfo=UTC)
    job.finished_at = job.started_at + timedelta(seconds=float(sys.argv[3]))
    for _ in range(int(sys.argv[4])):
        PrometheusJobMetrics().job_finished(job)
    """
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_start_is_a_no_op_without_a_multiprocess_dir(
    test_settings: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)
    assert metrics_server.start_metrics_server(test_settings, with_gauges=False) is False  # type: ignore[arg-type]
    metrics_server.reset_multiproc_dir()  # nothing to reset, no error


def test_reset_empties_the_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "counter_1.db").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "f").write_bytes(b"x")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path / "prom"))
    (tmp_path / "prom").mkdir()
    (tmp_path / "prom" / "counter_2.db").write_bytes(b"x")
    metrics_server.reset_multiproc_dir()
    assert list((tmp_path / "prom").iterdir()) == []
    assert (tmp_path / "counter_1.db").exists()  # only the configured directory is touched


def test_counters_from_two_processes_are_merged_and_served(tmp_path: Path) -> None:
    directory = tmp_path / "prom"
    directory.mkdir()
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(directory)}
    for args in (
        ["vector", "succeeded", "4", "3"],
        ["vector", "failed", "2", "1"],
        ["vector", "succeeded", "6", "2"],
    ):
        subprocess.run([sys.executable, "-c", CHILD, *args], env=env, check=True, timeout=60)
    port = _free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from prometheus_client import start_http_server\n"
            "from app.container import build_scrape_registry, init_metric_series\n"
            "from app.shared.config import Settings\n"
            "s = Settings(database_url='postgresql+asyncpg://u:p@h/d', redis_url='redis://h:6379/0',"
            " storage_backend='local', ip_hash_secret='x'*32)\n"
            "init_metric_series()\n"
            f"start_http_server({port}, registry=build_scrape_registry(s, with_gauges=False))\n"
            "time.sleep(30)\n",
        ],
        env=env,
    )
    try:
        body = ""
        for _ in range(50):
            try:
                body = urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2).read().decode()
                break
            except OSError:
                time.sleep(0.2)
        assert 'jobs_total{status="succeeded",type="vector"} 5.0' in body
        assert 'jobs_total{status="failed",type="vector"} 1.0' in body
        assert 'jobs_total{status="canceled",type="sketch"} 0.0' in body  # created at zero
        assert 'job_duration_seconds_count{type="vector"} 6.0' in body
        assert 'job_duration_seconds_sum{type="vector"} 26.0' in body  # 3*4 + 1*2 + 2*6
    finally:
        server.kill()
        server.wait(timeout=10)
