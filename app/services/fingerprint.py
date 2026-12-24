import hashlib
import json
from typing import Any
from uuid import UUID


def canonical_request_fingerprint(
    *,
    operation: str,
    target_id: UUID | str,
    payload: dict[str, Any],
) -> str:
    canonical = json.dumps(
        {
            "operation": operation,
            "target_id": str(target_id),
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
