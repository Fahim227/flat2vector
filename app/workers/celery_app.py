from typing import Any

from celery.signals import setup_logging

from app.shared.config import get_settings
from app.shared.logging import configure_logging
from app.workers.config import create_celery

settings = get_settings()
celery_app = create_celery(settings)


@setup_logging.connect
def _configure_logging(**_: Any) -> None:
    configure_logging(settings)
