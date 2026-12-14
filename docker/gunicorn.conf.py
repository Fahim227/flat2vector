"""Gunicorn hooks for the API container (loaded from the working directory).

The master serves the internal /metrics port; the worker processes write their counters to
PROMETHEUS_MULTIPROC_DIR. Dev runs plain uvicorn and never loads this file.
"""

from typing import Any

from prometheus_client import multiprocess

from app.metrics_server import reset_multiproc_dir, start_metrics_server
from app.shared.config import get_settings


def on_starting(server: Any) -> None:
    reset_multiproc_dir()


def when_ready(server: Any) -> None:
    start_metrics_server(get_settings(), with_gauges=True)


def child_exit(server: Any, worker: Any) -> None:
    multiprocess.mark_process_dead(worker.pid)  # type: ignore[no-untyped-call]
