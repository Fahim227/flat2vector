import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger(__name__)

CANCEL_FLAG_TTL_S = 86400
_BACKEND_ERRORS = (RedisError, OSError, TimeoutError)


def _key(job_id: str) -> str:
    return f"job:{job_id}:cancel"


class RedisCancelFlags:
    """The 'stop now' flag of a job: one Redis key with a TTL. Never raises."""

    def __init__(self, redis: Redis, ttl_s: int = CANCEL_FLAG_TTL_S) -> None:
        self._redis = redis
        self._ttl_s = ttl_s

    async def set(self, job_id: str) -> None:
        try:
            await self._redis.set(_key(job_id), 1, ex=self._ttl_s)
        except _BACKEND_ERRORS:
            log.warning("cancel_flag_unavailable", op="set", exc_info=True)

    async def is_set(self, job_id: str) -> bool:
        try:
            return bool(await self._redis.exists(_key(job_id)))
        except _BACKEND_ERRORS:
            log.warning("cancel_flag_unavailable", op="is_set", exc_info=True)
            return False
