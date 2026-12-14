from typing import Any

import structlog
from celery.signals import setup_logging, task_postrun, task_prerun, worker_init

from app.metrics_server import reset_multiproc_dir, start_metrics_server
from app.shared.config import ConfigError, get_settings
from app.shared.logging import configure_logging, request_id
from app.shared.sentry import init_sentry
from app.workers.config import create_celery
from app.workers.context import request_id_from

settings = get_settings()
celery_app = create_celery(settings)
init_sentry(settings)

_request_id_tokens: dict[str, Any] = {}


@setup_logging.connect
def _configure_logging(**_: Any) -> None:
    configure_logging(settings)


@worker_init.connect
def _check_vectorizer_script(**_: Any) -> None:
    if not settings.vectorizer_script.is_file():
        raise ConfigError(f"VECTORIZER_SCRIPT not found: {settings.vectorizer_script}")


@worker_init.connect
def _start_metrics_server(**_: Any) -> None:
    """Runs in the worker's main process, before any pool process is forked."""
    reset_multiproc_dir()
    start_metrics_server(settings, with_gauges=False)


@task_prerun.connect
def _bind_task_context(task_id: str | None = None, task: Any = None, **_: Any) -> None:
    rid = request_id_from(task.request) if task is not None else None
    if task_id is not None:
        _request_id_tokens[task_id] = request_id.set(rid)
    structlog.contextvars.bind_contextvars(task_id=task_id, task_name=getattr(task, "name", None))


@task_postrun.connect
def _reset_task_context(task_id: str | None = None, **_: Any) -> None:
    token = _request_id_tokens.pop(task_id, None) if task_id is not None else None
    if token is not None:
        request_id.reset(token)
    structlog.contextvars.unbind_contextvars("task_id", "task_name")
