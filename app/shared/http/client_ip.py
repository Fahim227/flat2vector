import hashlib
import hmac

from fastapi import Request


def hash_ip(ip: str, secret: str) -> str:
    return hmac.new(secret.encode(), ip.encode(), hashlib.sha256).hexdigest()


def client_ip_hash(request: Request) -> str:
    """FastAPI dependency. Uses the socket peer (``request.client.host``).

    Behind a proxy, uvicorn rewrites it from ``X-Forwarded-For`` only for connections from
    ``FORWARDED_ALLOW_IPS``; this code never reads that header.
    """
    ip = request.client.host if request.client is not None else "unknown"
    return hash_ip(ip, request.app.state.settings.ip_hash_secret.get_secret_value())
