"""Shared domain types, base models, UTC timestamps, and canonical hashing."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import Enum
from types import MappingProxyType
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]*$",
    ),
]

StepId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$",
    ),
]

OutputKey = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]*$",
    ),
]

SemVer = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=5,
        max_length=128,
        pattern=r"^\d+\.\d+\.\d+(-[a-zA-Z0-9.-]+)?$",
    ),
]

Sha256Hex = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    ),
]


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware UTC datetimes.")
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_ensure_utc)]


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def reject_json_constant(token: str) -> Any:
    """Reject non-standard JSON constants (NaN, Infinity, -Infinity)."""
    raise ValueError(f"Non-standard JSON constant is not allowed: {token}")


def reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject JSON objects containing duplicate keys at any nesting level."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key is not allowed: {key!r}")
        result[key] = value
    return result


def deep_freeze(value: Any) -> Any:
    """Recursively convert mutable dicts and lists into immutable read-only equivalents."""
    if isinstance(value, MappingProxyType):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({k: deep_freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(deep_freeze(item) for item in value)
    if isinstance(value, tuple):
        return tuple(deep_freeze(item) for item in value)
    return value


def deep_thaw(value: Any) -> Any:
    """Recursively copy nested mappings/tuples into plain JSON-compatible dicts/lists."""
    if isinstance(value, Mapping):
        return {str(k): deep_thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [deep_thaw(item) for item in value]
    return value


def _normalize_for_canonical_json(value: Any) -> Any:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float is not allowed in canonical JSON: {value}")
        # Normalize -0.0 to 0.0 for deterministic serialization.
        return 0.0 if value == 0.0 else value
    if isinstance(value, datetime):
        return _ensure_utc(value).isoformat()
    if isinstance(value, Enum):
        return _normalize_for_canonical_json(value.value)
    if isinstance(value, BaseModel):
        return _normalize_for_canonical_json(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {
            str(k): _normalize_for_canonical_json(v)
            for k, v in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple)):
        # Preserve sequence order; never sort order-sensitive collections.
        return [_normalize_for_canonical_json(item) for item in value]
    raise TypeError(f"Unsupported type for canonical JSON serialization: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Serialize a value to canonical JSON for stable hashing and persistence.

    Canonical serialization rules:
    1. Dictionary keys are converted to strings and sorted lexicographically recursively.
    2. List and tuple element order is strictly preserved.
    3. Compact separators ``(",", ":")`` are used with no extraneous whitespace.
    4. UTF-8 characters are preserved via ``ensure_ascii=False``.
    5. Non-finite floats (``NaN``, ``Infinity``, ``-Infinity``) are rejected.
    6. Timezone-aware datetimes are normalized to UTC ISO-8601 strings; naive datetimes fail.
    """
    normalized = _normalize_for_canonical_json(value)
    return json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_hex(value: Any) -> str:
    """Return the lowercase SHA-256 hex digest of a value's canonical JSON encoding."""
    payload = canonical_json(value).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class FrozenContract(BaseModel):
    """Immutable strict Pydantic base model for contracts and definitions."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )
