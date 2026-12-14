import asyncio

from celery import shared_task

from app import container
from app.workers.config import QUEUE_MAINTENANCE, TASK_CLEANUP, TASK_SWEEP_STUCK


@shared_task(name=TASK_SWEEP_STUCK, queue=QUEUE_MAINTENANCE, ignore_result=True)
def sweep_stuck_jobs() -> None:
    asyncio.run(container.sweep_stuck_jobs())


@shared_task(name=TASK_CLEANUP, queue=QUEUE_MAINTENANCE, ignore_result=True)
def cleanup_expired() -> None:
    asyncio.run(container.cleanup_expired())
