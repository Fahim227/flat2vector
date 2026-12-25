import hmac

from fastapi import Request

from app.shared.errors import NotFound, Unauthorized

_SCHEME = "bearer "


def admin_enabled(request: Request) -> None:
    """FastAPI dependency: 404 when ADMIN_API_KEY is unset, so the admin API is not advertised."""
    if request.app.state.settings.admin_api_key is None:
        raise NotFound("Not found")


def require_admin_key(request: Request) -> None:
    """FastAPI dependency: 401 unless ``Authorization: Bearer <ADMIN_API_KEY>`` matches (constant time)."""
    configured = request.app.state.settings.admin_api_key
    if configured is None:
        raise NotFound("Not found")
    header = request.headers.get("authorization", "")
    presented = header[len(_SCHEME) :].strip() if header.lower().startswith(_SCHEME) else ""
    if not hmac.compare_digest(presented.encode(), configured.get_secret_value().encode()):
        raise Unauthorized("A valid admin API key is required.")
