import hashlib
import hmac
from typing import Annotated

from fastapi import Header, Request

CLIENT_ID_PATTERN = r"^[A-Za-z0-9_-]{22,64}$"


def hash_client_id(client_id: str, secret: str) -> str:
    # The prefix keeps a client-id hash from ever equalling an IP hash (hash_ip) of the same string.
    return hmac.new(secret.encode(), b"client-id:" + client_id.encode(), hashlib.sha256).hexdigest()


def _hash(request: Request, value: str) -> str:
    return hash_client_id(value, request.app.state.settings.ip_hash_secret.get_secret_value())


def optional_client_id_hash(
    request: Request,
    x_client_id: Annotated[
        str | None,
        Header(alias="X-Client-Id", min_length=22, max_length=64, pattern=CLIENT_ID_PATTERN),
    ] = None,
) -> str | None:
    """FastAPI dependency: the HMAC of the optional X-Client-Id header, or None when absent."""
    return _hash(request, x_client_id) if x_client_id is not None else None


def client_id_hash(
    request: Request,
    x_client_id: Annotated[
        str,
        Header(alias="X-Client-Id", min_length=22, max_length=64, pattern=CLIENT_ID_PATTERN),
    ],
) -> str:
    """FastAPI dependency: the HMAC of the required X-Client-Id header (422 when missing or malformed)."""
    return _hash(request, x_client_id)
