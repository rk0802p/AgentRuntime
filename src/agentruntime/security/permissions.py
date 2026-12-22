"""Resource size checks and safe summary helpers for authorization boundaries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agentruntime.exceptions import PolicyError
from agentruntime.models.common import canonical_json
from agentruntime.security.redaction import redact_value


def serialized_json_bytes(value: Any) -> int:
    """Return UTF-8 byte length of canonical JSON encoding for ``value``."""
    encoded = canonical_json(value)
    return len(encoded.encode("utf-8"))


def validate_argument_size(arguments: Mapping[str, Any], max_bytes: int) -> int:
    """Verify canonical serialized ``arguments`` do not exceed ``max_bytes``.

    Note: This checks already-constructed Python objects before handler dispatch;
    it does not prevent prior caller-side memory allocation.
    """
    try:
        size = serialized_json_bytes(dict(arguments))
    except (TypeError, ValueError) as exc:
        raise PolicyError(
            f"Operation arguments are not valid canonical JSON: {exc}",
            code="INVALID_ARGUMENTS",
        ) from exc
    if size > max_bytes:
        raise PolicyError(
            f"Operation arguments size ({size} bytes) exceeds maximum ({max_bytes} bytes).",
            code="ARGUMENT_SIZE_EXCEEDED",
            details={"actual_bytes": size, "max_bytes": max_bytes},
        )
    return size


def validate_result_size(result: Mapping[str, Any], max_bytes: int) -> int:
    """Verify canonical serialized handler ``result`` does not exceed ``max_bytes``.

    Note: This rejects already-returned oversized results before persisting them;
    it cannot interrupt memory allocation inside an arbitrary trusted Python handler.
    """
    try:
        size = serialized_json_bytes(dict(result))
    except (TypeError, ValueError) as exc:
        raise PolicyError(
            f"Operation result is not valid canonical JSON: {exc}",
            code="INVALID_RESULT",
        ) from exc
    if size > max_bytes:
        raise PolicyError(
            f"Operation result size ({size} bytes) exceeds maximum ({max_bytes} bytes).",
            code="RESULT_SIZE_EXCEEDED",
            details={"actual_bytes": size, "max_bytes": max_bytes},
        )
    return size


def build_redacted_summary(
    handler_name: str,
    arguments: Mapping[str, Any],
    *,
    extra_secrets: Sequence[str] = (),
    max_length: int = 500,
) -> str:
    """Build a human-readable, redacted summary of an operation for audits/approvals.

    Never reuse this redacted summary as executable request arguments or for
    authorization hashing.
    """
    sanitized = redact_value(dict(arguments), extra_secrets=extra_secrets)
    try:
        body = canonical_json(sanitized)
    except (TypeError, ValueError):
        body = repr(sanitized)
    summary = f"{handler_name}({body})"
    if len(summary) > max_length:
        return summary[: max_length - 3] + "..."
    return summary
