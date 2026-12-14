from collections.abc import Iterable
from datetime import UTC

import structlog
from prometheus_client.core import GaugeMetricFamily, Metric
from redis import Redis
from redis.exceptions import RedisError

from app.features.sketch_jobs.adapters.redis_budget import budget_hash_key
from app.features.sketch_jobs.domain import MICROS_PER_USD, usd_to_micros
from app.shared.ports import Clock

log = structlog.get_logger(__name__)


class AiBudgetCollector:
    """Reads today's AI budget from Redis at scrape time (a gauge, so no per-process state).

    Sync on purpose: prometheus_client collectors run in the metrics server's thread. When Redis is
    down the gauges are left out of the scrape, and the alert on them stays silent.
    """

    def __init__(self, redis: Redis, *, cap_usd: float, clock: Clock) -> None:
        self._redis = redis
        self._cap_micros = usd_to_micros(cap_usd)
        self._cap_usd = cap_usd
        self._clock = clock

    def collect(self) -> Iterable[Metric]:
        today = self._clock.now().astimezone(UTC).date()
        try:
            spent, reserved = self._redis.hmget(budget_hash_key(today), "spent", "reserved")
        except RedisError:
            log.warning("ai_budget_metric_failed", exc_info=True)
            return
        used = int(spent or 0) + int(reserved or 0)
        remaining = GaugeMetricFamily(
            "ai_budget_remaining_usd", "Estimated AI budget left today (UTC), reserved spend included"
        )
        remaining.add_metric([], max(self._cap_micros - used, 0) / MICROS_PER_USD)
        cap = GaugeMetricFamily("ai_budget_cap_usd", "Daily AI budget cap")
        cap.add_metric([], self._cap_usd)
        yield remaining
        yield cap
