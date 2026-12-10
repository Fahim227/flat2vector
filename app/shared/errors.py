from typing import ClassVar


class DomainError(Exception):
    """Base class for all domain errors. Subclasses override ``code``, ``title`` and ``status``."""

    code: ClassVar[str] = "domain_error"
    title: ClassVar[str] = "Domain error"
    status: ClassVar[int] = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFound(DomainError):
    code = "not_found"
    title = "Not found"
    status = 404


class InvalidState(DomainError):
    code = "invalid_state"
    title = "Invalid state"
    status = 409
