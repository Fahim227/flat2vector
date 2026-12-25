from typing import ClassVar


class DomainError(Exception):
    """Base class for all domain errors. Subclasses override ``code``, ``title`` and ``status``."""

    code: ClassVar[str] = "domain_error"
    title: ClassVar[str] = "Domain error"
    status: ClassVar[int] = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def problem_title(self) -> str:
        return self.title

    def headers(self) -> dict[str, str]:
        """Extra response headers for the problem response."""
        return {}


class NotFound(DomainError):
    code = "not_found"
    title = "Not found"
    status = 404


class InvalidState(DomainError):
    code = "invalid_state"
    title = "Invalid state"
    status = 409


class RateLimited(DomainError):
    code = "rate_limited"
    title = "Too many requests"
    status = 429

    def __init__(self, message: str, *, retry_after_s: int, title: str | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = max(1, retry_after_s)
        self._title = title

    def problem_title(self) -> str:
        return self._title if self._title is not None else self.title

    def headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.retry_after_s)}


class ServiceUnavailable(DomainError):
    code = "service_unavailable"
    title = "Service unavailable"
    status = 503


class Unauthorized(DomainError):
    code = "unauthorized"
    title = "Unauthorized"
    status = 401

    def headers(self) -> dict[str, str]:
        return {"WWW-Authenticate": "Bearer"}
