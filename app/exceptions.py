from typing import Any


class DomainError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class NotFoundError(DomainError):
    def __init__(self, code: str = "not_found", message: str = "Resource not found") -> None:
        super().__init__(code=code, message=message, status_code=404)


class ConflictError(DomainError):
    def __init__(
        self,
        code: str = "conflict",
        message: str = "Request conflicts with current resource state",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code=code, message=message, status_code=409, details=details)


class PreconditionFailedError(DomainError):
    def __init__(
        self,
        code: str = "version_conflict",
        message: str = "Resource version does not match If-Match precondition",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code=code, message=message, status_code=412, details=details)


class PreconditionRequiredError(DomainError):
    def __init__(
        self,
        code: str = "precondition_required",
        message: str = "If-Match header with expected version is required",
    ) -> None:
        super().__init__(code=code, message=message, status_code=428)


class ValidationDomainError(DomainError):
    def __init__(
        self,
        code: str = "invalid_request",
        message: str = "Request validation failed",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code=code, message=message, status_code=422, details=details)
