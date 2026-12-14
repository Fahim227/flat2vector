"""Daily AI budget on Redis: one hash per UTC day, reserve and settle as Lua scripts."""

from datetime import UTC, date

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.features.sketch_jobs.domain import (
    AiBudgetExhausted,
    AiBudgetUnavailable,
    AiUsage,
    BudgetReservation,
    seconds_until_utc_midnight,
    usd_to_micros,
)
from app.shared.ports import Clock

log = structlog.get_logger(__name__)

KEY_TTL_S = 3 * 86400

_RESERVE = """
-- KEYS[1] hash; ARGV: cap, amount, ttl
local spent = tonumber(redis.call('HGET', KEYS[1], 'spent') or '0')
local reserved = tonumber(redis.call('HGET', KEYS[1], 'reserved') or '0')
if spent + reserved + tonumber(ARGV[2]) > tonumber(ARGV[1]) then return 0 end
redis.call('HINCRBY', KEYS[1], 'reserved', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""

_SETTLE = """
-- KEYS[1] hash, KEYS[2] settled set; ARGV: job_id, reserved_amount, charged, calls, images, ttl
if redis.call('SADD', KEYS[2], ARGV[1]) == 0 then return 0 end
redis.call('EXPIRE', KEYS[2], ARGV[6])
local left = tonumber(redis.call('HGET', KEYS[1], 'reserved') or '0') - tonumber(ARGV[2])
if left < 0 then left = 0 end
redis.call('HSET', KEYS[1], 'reserved', left)
redis.call('HINCRBY', KEYS[1], 'spent', ARGV[3])
redis.call('HINCRBY', KEYS[1], 'calls', ARGV[4])
redis.call('HINCRBY', KEYS[1], 'images', ARGV[5])
redis.call('EXPIRE', KEYS[1], ARGV[6])
return 1
"""


def budget_hash_key(day: date) -> str:
    return f"ai:budget:{day.isoformat()}"


class RedisAiBudget:
    def __init__(self, redis: Redis, *, cap_usd: float, cost_per_image_usd: float, clock: Clock) -> None:
        self._redis = redis
        self._cap_micros = usd_to_micros(cap_usd)
        self._unit_micros = usd_to_micros(cost_per_image_usd)
        self._clock = clock
        self._reserve_script = redis.register_script(_RESERVE)
        self._settle_script = redis.register_script(_SETTLE)

    async def reserve(self, job_id: str, images: int) -> BudgetReservation:
        now = self._clock.now()
        today = now.astimezone(UTC).date()
        amount = images * self._unit_micros
        try:
            granted = await self._reserve_script(
                keys=[budget_hash_key(today)], args=[self._cap_micros, amount, KEY_TTL_S]
            )
        except RedisError as exc:
            log.error("ai_budget_unavailable", job_id=job_id, exc_info=True)
            raise AiBudgetUnavailable from exc
        if int(granted) == 0:
            log.warning("ai_budget_exhausted", job_id=job_id, images=images, day=today.isoformat())
            raise AiBudgetExhausted(retry_after_s=seconds_until_utc_midnight(now))
        log.info("ai_budget_reserved", job_id=job_id, images=images, day=today.isoformat())
        return BudgetReservation(job_id, today, images, self._unit_micros)

    async def settle(self, reservation: BudgetReservation, *, images: int, calls: int) -> None:
        charged_images = min(max(images, 0), reservation.images)
        key = budget_hash_key(reservation.day)
        try:
            applied = await self._settle_script(
                keys=[key, f"{key}:settled"],
                args=[
                    reservation.job_id,
                    reservation.amount_micros,
                    charged_images * reservation.unit_cost_micros,
                    max(calls, 0),
                    charged_images,
                    KEY_TTL_S,
                ],
            )
        except RedisError as exc:
            raise AiBudgetUnavailable from exc
        if int(applied) == 0:
            log.info("ai_budget_already_settled", job_id=reservation.job_id)

    async def usage(self, day: date) -> AiUsage | None:
        try:
            raw = await self._redis.hgetall(budget_hash_key(day))
        except RedisError as exc:
            raise AiBudgetUnavailable from exc
        if not raw:
            return None
        fields = {(k.decode() if isinstance(k, bytes) else k): int(v) for k, v in raw.items()}
        return AiUsage(
            day=day,
            calls=fields.get("calls", 0),
            images=fields.get("images", 0),
            spent_micros=fields.get("spent", 0),
            reserved_micros=fields.get("reserved", 0),
        )
