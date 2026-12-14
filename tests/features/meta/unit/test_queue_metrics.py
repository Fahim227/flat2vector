from typing import Any, cast

from redis.exceptions import ConnectionError as RedisConnectionError

from app.features.meta.adapters.queue_metrics import QueueLengthCollector


class FakeSyncRedis:
    def __init__(self, lengths: dict[str, int], error: Exception | None = None) -> None:
        self.lengths = lengths
        self.error = error

    def llen(self, key: str) -> int:
        if self.error is not None:
            raise self.error
        return self.lengths.get(key, 0)


def test_one_sample_per_queue() -> None:
    redis = FakeSyncRedis({"vector": 7, "ai": 2})
    (family,) = QueueLengthCollector(cast(Any, redis), ["ai", "vector", "maintenance"]).collect()
    assert family.name == "celery_queue_length"
    assert {s.labels["queue"]: s.value for s in family.samples} == {"ai": 2, "vector": 7, "maintenance": 0}


def test_redis_down_leaves_the_metric_out() -> None:
    redis = FakeSyncRedis({}, error=RedisConnectionError("down"))
    assert list(QueueLengthCollector(cast(Any, redis), ["vector"]).collect()) == []
