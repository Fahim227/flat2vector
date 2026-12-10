import re
import time
from collections.abc import Callable

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.shared.http.problem import problem_response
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


MAX_REQUEST_BYTES = 21 * 1024 * 1024  # 21 MiB: the 20 MiB file limit plus multipart overhead


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int = MAX_REQUEST_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for key, value in scope["headers"]:
            if key == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break
                if declared > self.max_bytes:
                    await self._reject(scope, receive, send)
                    return
                break

        received = 0
        response_started = False
        rejected = False

        async def limited_receive() -> Message:
            nonlocal received, rejected
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # Answer 413 right here: frameworks between us and the route may turn the
                    # exception below into a different error (FastAPI maps body-parse errors to 400).
                    if not response_started:
                        rejected = True
                        await self._reject(scope, receive, send)
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if rejected:
                return  # the 413 is already on the wire; drop whatever the app says next
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not rejected:
                raise
        except Exception:
            if not rejected:
                raise

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = problem_response(
            status=413,
            code="file_too_large",
            title="File too large",
            detail="The request body is larger than 21 MB.",
            request_id=scope.get("state", {}).get("request_id"),
        )
        await response(scope, receive, send)
