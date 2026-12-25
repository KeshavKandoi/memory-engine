import base64
import hashlib
import hmac
import json

from app.exceptions import DomainError


def _compute_signature(secret: str, user_id: str, position: int) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        f"{user_id}:{position}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return digest[:32]


def encode_cursor(*, secret: str, user_id: str, position: int) -> str:
    payload = {
        "p": position,
        "s": _compute_signature(secret, user_id, position),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(*, secret: str, user_id: str, cursor: str) -> int:
    if not cursor or len(cursor) > 256:
        raise DomainError(
            code="invalid_cursor", message="Invalid change feed cursor", status_code=400
        )
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DomainError(
            code="invalid_cursor",
            message="Invalid change feed cursor",
            status_code=400,
        ) from exc

    if not isinstance(payload, dict):
        raise DomainError(
            code="invalid_cursor", message="Invalid change feed cursor", status_code=400
        )
    position = payload.get("p")
    sig = payload.get("s")
    if not isinstance(position, int) or isinstance(position, bool) or position < 0:
        raise DomainError(
            code="invalid_cursor", message="Invalid change feed cursor", status_code=400
        )
    if not isinstance(sig, str) or not sig.isascii():
        raise DomainError(
            code="invalid_cursor", message="Invalid change feed cursor", status_code=400
        )

    expected = _compute_signature(secret, user_id, position)
    if not hmac.compare_digest(sig, expected):
        raise DomainError(
            code="invalid_cursor",
            message="Cursor does not match caller or failed integrity verification",
            status_code=400,
        )
    return position
