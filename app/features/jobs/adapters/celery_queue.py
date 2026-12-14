from celery import Celery

from app.features.jobs.domain import Job, JobType
from app.shared.logging import request_id
from app.workers.config import QUEUE_AI, QUEUE_VECTOR, TASK_SKETCH_RUN, TASK_VECTOR_RUN

_ROUTES: dict[JobType, tuple[str, str]] = {
    JobType.VECTOR: (TASK_VECTOR_RUN, QUEUE_VECTOR),
    JobType.SKETCH: (TASK_SKETCH_RUN, QUEUE_AI),
}


class CeleryJobQueue:
    def __init__(self, celery: Celery) -> None:
        self._celery = celery

    def enqueue(self, job: Job) -> None:
        route = _ROUTES.get(job.type)
        if route is None:
            raise ValueError(f"No queue for job type {job.type.value}")
        name, queue = route
        rid = request_id.get()
        self._celery.send_task(
            name,
            args=[job.id],
            queue=queue,
            task_id=job.id,  # the job id is the Celery task id, so a cancel can revoke it
            headers={"request_id": rid} if rid else None,
        )

    def revoke(self, job: Job) -> None:
        self._celery.control.revoke(job.id)
