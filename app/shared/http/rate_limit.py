"""Per-request record of the last rate-limit decision, turned into RateLimit-* headers."""

from contextvars import ContextVar
from dataclasses import dataclass

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.shared.ports import RateLimitDecision, RateLimiter


@dataclass
class RateLimitRecord:
    """One per request. Mutable so it survives context copies (threads, tasks)."""

    decision: RateLimitDecision | None = None


current_rate_limit: ContextVar[RateLimitRecord | None] = ContextVar("current_rate_limit", default=None)


class RecordingRateLimiter:
    def __init__(self, inner: RateLimiter) -> None:
        self._inner = inner

    async def hit(self, bucket: str, key: str) -> RateLimitDecision:
        decision = await self._inner.hit(bucket, key)
        record = current_rate_limit.get()
        if record is not None and not decision.degraded:
            record.decision = decision
        return decision


class RateLimitHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        record = RateLimitRecord()
        token = current_rate_limit.set(record)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start" and record.decision is not None:
                headers = MutableHeaders(scope=message)
                headers["RateLimit-Limit"] = str(record.decision.limit)
                headers["RateLimit-Remaining"] = str(record.decision.remaining)
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            current_rate_limit.reset(token)
