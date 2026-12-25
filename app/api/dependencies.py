import re

from fastapi import Depends, Header, Request

from app.config import Settings, get_settings
from app.exceptions import DomainError, PreconditionRequiredError
from app.services.memory_service import MemoryService

_SAFE_USER_ID_RE = re.compile(r"^[A-Za-z0-9._:@\-]{1,128}$")
_IF_MATCH_RE = re.compile(r'^(?:W/)?("?)([0-9]{1,19})\1$')


def get_memory_service(request: Request) -> MemoryService:
    return request.app.state.memory_service


def get_caller_user_id(
    x_user_id: str | None = Header(
        default=None,
        alias="X-User-ID",
        description="Required caller identifier (simulated identity, not production auth).",
    ),
    settings: Settings = Depends(get_settings),
) -> str:
    if x_user_id is None or not x_user_id.strip():
        raise DomainError(
            code="missing_user_id",
            message="X-User-ID header is required",
            status_code=400,
        )
    if len(x_user_id) > settings.max_user_id_length or not _SAFE_USER_ID_RE.match(x_user_id):
        raise DomainError(
            code="invalid_user_id",
            message="X-User-ID header contains invalid characters or exceeds maximum length",
            status_code=400,
        )
    return x_user_id


def parse_optional_if_match(
    if_match: str | None = Header(
        default=None,
        alias="If-Match",
        description='Expected commitment version or quoted ETag (for example `"1"`).',
    ),
) -> int | None:
    if if_match is None or not if_match.strip():
        return None
    match = _IF_MATCH_RE.match(if_match.strip())
    if match is None:
        raise DomainError(
            code="invalid_if_match",
            message="If-Match header must contain a positive integer version or quoted ETag",
            status_code=400,
        )
    version = int(match.group(2))
    if version < 1:
        raise DomainError(
            code="invalid_if_match",
            message="If-Match version must be at least 1",
            status_code=400,
        )
    return version


def require_if_match(
    if_match: str | None = Header(
        default=None,
        alias="If-Match",
        description='Required expected commitment version or quoted ETag (for example `"1"`).',
    ),
) -> int:
    parsed = parse_optional_if_match(if_match)
    if parsed is None:
        raise PreconditionRequiredError()
    return parsed


def require_idempotency_key(
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Required unique key for idempotent candidate confirmation (1-255 chars).",
    ),
) -> str:
    if idempotency_key is None or not idempotency_key.strip():
        raise DomainError(
            code="missing_idempotency_key",
            message="Idempotency-Key header is required",
            status_code=400,
        )
    key = idempotency_key.strip()
    if len(key) > 255:
        raise DomainError(
            code="invalid_idempotency_key",
            message="Idempotency-Key header exceeds 255 characters",
            status_code=400,
        )
    return key
