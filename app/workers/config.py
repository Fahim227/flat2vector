from celery import Celery
from kombu import Queue

from app.shared.config import Settings

QUEUE_AI = "ai"
QUEUE_VECTOR = "vector"
QUEUE_MAINTENANCE = "maintenance"

TASK_VECTOR_RUN = "vector.run"
TASK_SKETCH_RUN = "sketch.run"
TASK_SKETCH_STYLE = "sketch.style"
TASK_SKETCH_FINALIZE = "sketch.finalize"
TASK_AI_USAGE_ROLLUP = "maintenance.ai_usage_rollup"

AI_USAGE_ROLLUP_EVERY_S = 3600.0


def create_celery(settings: Settings) -> Celery:
    app = Celery("flat2vector")
    app.conf.update(
        broker_url=settings.redis_url,
        result_backend=settings.redis_url,
        task_queues=(Queue(QUEUE_AI), Queue(QUEUE_VECTOR), Queue(QUEUE_MAINTENANCE)),
        include=[
            "app.features.meta.tasks",
            "app.features.vector_jobs.tasks",
            "app.features.sketch_jobs.tasks",
        ],
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        result_expires=3600,
        task_ignore_result=True,
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        worker_hijack_root_logger=False,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"socket_connect_timeout": 1.0},
        redis_socket_connect_timeout=1.0,
        beat_schedule={
            "ai-usage-rollup": {
                "task": TASK_AI_USAGE_ROLLUP,
                "schedule": AI_USAGE_ROLLUP_EVERY_S,
                "options": {"queue": QUEUE_MAINTENANCE},
            }
        },
    )
    return app
