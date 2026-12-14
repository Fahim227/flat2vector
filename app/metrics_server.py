"""The internal Prometheus /metrics server, started by gunicorn's master and by each Celery worker.

It is a separate listener on METRICS_PORT, never part of the public API app, so Caddy (which only
proxies the API port) cannot expose it. It needs PROMETHEUS_MULTIPROC_DIR: every process that counts
something writes its values there and this server merges them.
"""

import os
import shutil
from pathlib import Path

import structlog
from prometheus_client import start_http_server

from app.container import build_scrape_registry, init_metric_series
from app.shared.config import Settings

log = structlog.get_logger(__name__)


def multiproc_dir() -> Path | None:
    value = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    return Path(value) if value else None


def reset_multiproc_dir() -> None:
    """Empty the shared directory. Call once, in the parent process, before any child is forked."""
    directory = multiproc_dir()
    if directory is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    for entry in directory.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def start_metrics_server(settings: Settings, *, with_gauges: bool) -> bool:
    """Serve /metrics on METRICS_PORT; False (and nothing started) without PROMETHEUS_MULTIPROC_DIR."""
    if multiproc_dir() is None:
        log.info("metrics_server_disabled", reason="PROMETHEUS_MULTIPROC_DIR is not set")
        return False
    init_metric_series()
    start_http_server(
        settings.metrics_port, registry=build_scrape_registry(settings, with_gauges=with_gauges)
    )
    log.info("metrics_server_started", port=settings.metrics_port, with_gauges=with_gauges)
    return True
