import re
import time
from collections.abc import Callable

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.shared.ids import new_id
from app.shared.logging import request_id

_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _default_request_id() -> str:
    return new_id("req")


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp, new_request_id: Callable[[], str] = _default_request_id) -> None:
        self.app = app
        self.new_request_id = new_request_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = ""
        for key, value in scope["headers"]:
            if key == b"x-request-id":
                incoming = value.decode("latin-1")
                break
        rid = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else self.new_request_id()
        scope.setdefault("state", {})["request_id"] = rid

        status_code = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-Id"] = rid
            await send(message)

        logger = structlog.get_logger("app.http")
        start = time.perf_counter()
        token = request_id.set(rid)
        try:
            try:
                await self.app(scope, receive, send_with_id)
            except Exception:
                # The 500 handler logs the stack; this line only records the request.
                logger.info(
                    "http_request",
                    method=scope["method"],
                    path=scope["path"],
                    status_code=500,
                    duration_ms=round((time.perf_counter() - start) * 1000, 2),
                )
                raise
            logger.info(
                "http_request",
                method=scope["method"],
                path=scope["path"],
                status_code=status_code,
                duration_ms=round((time.perf_counter() - start) * 1000, 2),
            )
        finally:
            request_id.reset(token)
