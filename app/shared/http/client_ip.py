import hashlib
import hmac

from fastapi import Request


def hash_ip(ip: str, secret: str) -> str:
    return hmac.new(secret.encode(), ip.encode(), hashlib.sha256).hexdigest()


def client_ip_hash(request: Request) -> str:
    """FastAPI dependency. Uses the socket peer only; trusted-proxy handling arrives in B6."""
    ip = request.client.host if request.client is not None else "unknown"
    return hash_ip(ip, request.app.state.settings.ip_hash_secret.get_secret_value())
