import asyncio
from typing import Any

from celery import chord, shared_task

from app import container
from app.shared.logging import request_id
from app.workers.config import (
    QUEUE_AI,
    QUEUE_MAINTENANCE,
    TASK_AI_USAGE_ROLLUP,
    TASK_SKETCH_FINALIZE,
    TASK_SKETCH_RUN,
    TASK_SKETCH_STYLE,
)

SKETCH_STYLE_MAX_RETRIES = 3
SKETCH_RETRY_BACKOFF_S: tuple[int, ...] = (2, 8, 30)

# No Celery time limits: they do nothing on the threads pool. The Gemini adapter enforces its own
# per-call timeout. A chord that never completes leaves the job `running` until the B7 sweep.


@shared_task(
    bind=True,
    name=TASK_SKETCH_RUN,
    queue=QUEUE_AI,
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def run_sketch_job(self: Any, job_id: str) -> None:
    styles = asyncio.run(container.start_sketch_job(job_id))
    if not styles:
        return
    rid = request_id.get()
    headers = {"request_id": rid} if rid else None
    header = [
        self.app.signature(TASK_SKETCH_STYLE, args=(job_id, s), queue=QUEUE_AI, headers=headers)
        for s in styles
    ]
    callback = self.app.signature(TASK_SKETCH_FINALIZE, args=(job_id,), queue=QUEUE_AI, headers=headers)
    chord(header, app=self.app)(callback)


@shared_task(
    bind=True,
    name=TASK_SKETCH_STYLE,
    queue=QUEUE_AI,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=SKETCH_STYLE_MAX_RETRIES,
    ignore_result=False,  # chord headers must store their results
)
def generate_sketch_style(self: Any, job_id: str, style: str) -> dict[str, Any]:
    retries = self.request.retries
    outcome = asyncio.run(
        container.run_sketch_style(
            job_id, style, attempt=retries + 1, final=retries >= SKETCH_STYLE_MAX_RETRIES
        )
    )
    if outcome.get("retry"):
        raise self.retry(countdown=SKETCH_RETRY_BACKOFF_S[retries])
    return outcome


@shared_task(
    name=TASK_SKETCH_FINALIZE,
    queue=QUEUE_AI,
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def finalize_sketch_job(results: list[Any], job_id: str) -> None:
    asyncio.run(container.finalize_sketch_job(job_id, results))


@shared_task(name=TASK_AI_USAGE_ROLLUP, queue=QUEUE_MAINTENANCE, ignore_result=True)
def rollup_ai_usage() -> None:
    asyncio.run(container.rollup_ai_usage())
