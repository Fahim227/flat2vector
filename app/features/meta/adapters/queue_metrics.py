from collections.abc import Iterable, Sequence

import structlog
from prometheus_client.core import GaugeMetricFamily, Metric
from redis import Redis
from redis.exceptions import RedisError

log = structlog.get_logger(__name__)


class QueueLengthCollector:
    """Waiting tasks per Celery queue (the broker is Redis: one list per queue), read at scrape time."""

    def __init__(self, redis: Redis, queues: Sequence[str]) -> None:
        self._redis = redis
        self._queues = tuple(queues)

    def collect(self) -> Iterable[Metric]:
        family = GaugeMetricFamily(
            "celery_queue_length", "Tasks waiting in a Celery queue (not yet picked up)", labels=["queue"]
        )
        try:
            for queue in self._queues:
                family.add_metric([queue], int(self._redis.llen(queue)))
        except RedisError:
            log.warning("queue_length_metric_failed", exc_info=True)
            return
        yield family
