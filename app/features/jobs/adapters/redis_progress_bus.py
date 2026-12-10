import contextlib
import dataclasses
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import structlog
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError

from app.features.jobs.domain import EventType, ProgressEvent
from app.features.jobs.ports import ProgressBusUnavailable, ProgressSubscription
from app.features.jobs.state_machine import JobStatus

log = structlog.get_logger(__name__)

PROGRESS_TTL_S = 3600
SUBSCRIBE_CONFIRM_TIMEOUT_S = 2.0
POLL_TIMEOUT_S = 1.0  # per get_message call; stays below the client's socket_timeout=2
_BACKEND_ERRORS = (RedisError, OSError, TimeoutError)

_PUBLISH_LUA = (
    "local s=redis.call('INCR',KEYS[1]) redis.call('EXPIRE',KEYS[1],ARGV[2]) local p=s..'|'..ARGV[1] "
    "redis.call('SET',KEYS[2],p,'EX',ARGV[2]) redis.call('PUBLISH',KEYS[3],p) return s"
)


def _seq_key(job_id: str) -> str:
    return f"job:{job_id}:seq"


def _last_key(job_id: str) -> str:
    return f"job:{job_id}:last"


def _channel(job_id: str) -> str:
    return f"job:{job_id}"


def encode(event: ProgressEvent) -> str:
    body = json.dumps(
        {
            "type": event.type.value,
            "status": event.status.value,
            "stage": event.stage,
            "progress": event.progress,
            "message": event.message,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return f"{event.seq}|{body}"


def decode(raw: bytes | str) -> ProgressEvent | None:
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        seq_text, _, body_text = text.partition("|")
        seq = int(seq_text)
        body = json.loads(body_text)
        progress = body["progress"]
        stage = body["stage"]
        message = body["message"]
        if isinstance(progress, bool) or not isinstance(progress, int):
            return None
        if stage is not None and not isinstance(stage, str):
            return None
        if message is not None and not isinstance(message, str):
            return None
        return ProgressEvent(
            seq=seq,
            type=EventType(body["type"]),
            status=JobStatus(body["status"]),
            stage=stage,
            progress=progress,
            message=message,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _decode_or_log(raw: bytes | str) -> ProgressEvent | None:
    event = decode(raw)
    if event is None:
        log.warning("progress_event_malformed")
    return event


class RedisSubscription:
    def __init__(self, pubsub: PubSub) -> None:
        self._pubsub = pubsub

    async def events(self, heartbeat_s: float) -> AsyncIterator[ProgressEvent | None]:
        deadline = time.monotonic() + heartbeat_s
        while True:
            now = time.monotonic()
            if now >= deadline:
                yield None
                deadline = time.monotonic() + heartbeat_s
                continue
            try:
                message: dict[str, Any] | None = await self._pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=min(POLL_TIMEOUT_S, max(0.0, deadline - now))
                )
            except _BACKEND_ERRORS as exc:
                raise ProgressBusUnavailable(str(exc)) from exc
            if message is None or message.get("type") != "message":
                continue
            event = _decode_or_log(message["data"])
            if event is None:
                continue
            yield event
            deadline = time.monotonic() + heartbeat_s


class RedisProgressBus:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._publish_script = redis.register_script(_PUBLISH_LUA)

    async def publish(self, job_id: str, event: ProgressEvent) -> ProgressEvent:
        payload = encode(dataclasses.replace(event, seq=0)).partition("|")[2]
        try:
            seq = await self._publish_script(
                keys=[_seq_key(job_id), _last_key(job_id), _channel(job_id)],
                args=[payload, PROGRESS_TTL_S],
            )
        except _BACKEND_ERRORS as exc:
            raise ProgressBusUnavailable(str(exc)) from exc
        return dataclasses.replace(event, seq=int(seq))

    async def last(self, job_id: str) -> ProgressEvent | None:
        try:
            raw = await self._redis.get(_last_key(job_id))
        except _BACKEND_ERRORS as exc:
            raise ProgressBusUnavailable(str(exc)) from exc
        if raw is None:
            return None
        return _decode_or_log(raw)

    @asynccontextmanager
    async def subscribe(self, job_id: str) -> AsyncIterator[ProgressSubscription]:
        pubsub = self._redis.pubsub()
        try:
            try:
                await pubsub.subscribe(_channel(job_id))
                deadline = time.monotonic() + SUBSCRIBE_CONFIRM_TIMEOUT_S
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProgressBusUnavailable("subscription was not confirmed in time")
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=False, timeout=min(POLL_TIMEOUT_S, remaining)
                    )
                    if message is not None and message.get("type") == "subscribe":
                        break
            except _BACKEND_ERRORS as exc:
                raise ProgressBusUnavailable(str(exc)) from exc
            yield RedisSubscription(pubsub)
        finally:
            # Starlette cancels through anyio scopes; an unshielded await here would be re-cancelled.
            with anyio.CancelScope(shield=True), anyio.move_on_after(2), contextlib.suppress(Exception):
                await pubsub.aclose()
