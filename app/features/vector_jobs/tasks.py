import asyncio

from celery import shared_task

from app import container
from app.features.jobs.domain import RUN_HARD_LIMIT_S, JobType
from app.workers.config import QUEUE_VECTOR, TASK_VECTOR_RUN

VECTOR_SOFT_TIME_LIMIT_S = 150
VECTOR_TIME_LIMIT_S = RUN_HARD_LIMIT_S[JobType.VECTOR]


@shared_task(
    name=TASK_VECTOR_RUN,
    queue=QUEUE_VECTOR,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=VECTOR_SOFT_TIME_LIMIT_S,
    time_limit=VECTOR_TIME_LIMIT_S,
    ignore_result=True,
)
def run_vector_job(job_id: str) -> None:
    asyncio.run(container.run_vector_job(job_id))
