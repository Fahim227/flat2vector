from celery import shared_task

from app.workers.config import QUEUE_MAINTENANCE

PING_TASK_NAME = "meta.ping"
PING_QUEUE = QUEUE_MAINTENANCE


@shared_task(name=PING_TASK_NAME, ignore_result=False)
def ping() -> str:
    return "pong"
