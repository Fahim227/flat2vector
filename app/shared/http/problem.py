from collections.abc import Mapping

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.shared.errors import DomainError
from app.shared.http.security_headers import SECURITY_HEADERS

PROBLEM_JSON = "application/problem+json"


class ProblemOut(BaseModel):
    type: str
    title: str
    status: int
    code: str
    detail: str
    request_id: str | None


def problem_response(
    *,
    status: int,
    code: str,
    title: str,
    detail: str,
    request_id: str | None,
    extra: Mapping[str, object] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, object] = {
        "type": f"https://flat2vector.app/errors/{code}",
        "title": title,
        "status": status,
        "code": code,
        "detail": detail,
        "request_id": request_id,
        **(extra or {}),
    }
    return JSONResponse(
        body,
        status_code=status,
        media_type=PROBLEM_JSON,
        headers=dict(headers) if headers else None,
    )


async def domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, DomainError)
    return problem_response(
        status=exc.status,
        code=exc.code,
        title=exc.problem_title(),
        detail=exc.message,
        request_id=getattr(request.state, "request_id", None),
        headers=exc.headers() or None,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    rid: str | None = getattr(request.state, "request_id", None)
    # ServerErrorMiddleware runs outside RequestIdMiddleware: the ContextVar is already
    # reset, so pass the id explicitly and set the response header ourselves. The same goes for the
    # security headers: SecurityHeadersMiddleware never sees this response.
    structlog.get_logger("app.http").error("unhandled_exception", exc_info=exc, request_id=rid)
    return problem_response(
        status=500,
        code="internal_error",
        title="Internal server error",
        detail="An unexpected error occurred.",
        request_id=rid,
        headers={**SECURITY_HEADERS, **({"X-Request-Id": rid} if rid else {})},
    )


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    return problem_response(
        status=422,
        code="validation_error",
        title="Validation error",
        detail="The request is not valid.",
        request_id=getattr(request.state, "request_id", None),
        # Never echo ``input``: it may hold user data.
        extra={"errors": [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]},
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
