from typing import Any

from app.shared.logging import VALID_REQUEST_ID


def request_id_from(task_request: Any) -> str | None:
    """The request id a task was published with (``request_id`` attribute or message header)."""
    value = getattr(task_request, "request_id", None)
    if value is None:
        headers = getattr(task_request, "headers", None)
        if isinstance(headers, dict):
            value = headers.get("request_id")
    if isinstance(value, str) and VALID_REQUEST_ID.fullmatch(value):
        return value
    return None
