"""Centralized sensitive-data redaction for logs, events, and error diagnostics.

Important boundary:
- Diagnostic redaction protects logs, summaries, and error messages.
- Authorization hashing MUST always be computed from the canonical validated
  arguments BEFORE redaction so distinct operations cannot collide.
- Local SQLite storage is NOT an encrypted secrets vault.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

REDACTED_PLACEHOLDER = "[REDACTED]"

SENSITIVE_KEY_NAMES: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "x-api-key",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "token",
        "secret",
        "client_secret",
        "password",
        "passwd",
        "pwd",
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "private_key",
        "credential",
        "credentials",
        "bearer",
    }
)

_SENSITIVE_KEY_SUBSTRINGS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "private_key",
    "access_token",
    "refresh_token",
    "authorization",
    "credential",
)

_TEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Authorization: Bearer <token> or Basic <token>
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)[^\s,;\"']+"),
    # Bare Bearer <token>
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{8,}"),
    # Common API key / token prefixes (OpenAI/Anthropic/Google/AWS/GitHub/Slack/JWT)
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    re.compile(r"\bxox[bpaors]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
    # key=value or key: value for known secret names
    re.compile(
        r"(?i)((?:api[_-]?key|password|passwd|secret|access[_-]?token|refresh[_-]?token|"
        r"auth[_-]?token|client[_-]?secret)\s*[:=]\s*[\"']?)([^\s,;\"']+)"
    ),
)

_MAX_REDACT_DEPTH = 64
_CYCLE_PLACEHOLDER = "[REDACTED_CYCLE]"
_DEPTH_PLACEHOLDER = "[TRUNCATED_DEPTH]"


def is_sensitive_key(key: str) -> bool:
    """Return True if ``key`` matches known credential or secret field names."""
    normalized = key.strip().lower()
    if normalized in SENSITIVE_KEY_NAMES:
        return True
    return any(sub in normalized for sub in _SENSITIVE_KEY_SUBSTRINGS)


def redact_text(text: str, *, extra_secrets: Sequence[str] = ()) -> str:
    """Redact credential-like tokens and explicit secret strings from ``text``."""
    result = text
    # Sort longest-first so shorter overlapping secrets cannot leave unredacted suffixes.
    ordered_secrets = sorted(
        (s for s in extra_secrets if s and len(s) >= 4),
        key=len,
        reverse=True,
    )
    for secret in ordered_secrets:
        result = result.replace(secret, REDACTED_PLACEHOLDER)

    for pattern in _TEXT_PATTERNS:
        if pattern.groups in {1, 2}:
            result = pattern.sub(rf"\1{REDACTED_PLACEHOLDER}", result)
        else:
            result = pattern.sub(REDACTED_PLACEHOLDER, result)
    return result


def redact_value(
    value: Any,
    *,
    extra_secrets: Sequence[str] = (),
    max_depth: int = _MAX_REDACT_DEPTH,
) -> Any:
    """Recursively redact sensitive keys and credential patterns in structured values.

    Guards against cyclic references and excessively deep nesting to avoid
    ``RecursionError`` on untrusted payloads.
    """
    return _redact_value_bounded(
        value,
        extra_secrets=extra_secrets,
        depth=0,
        max_depth=max(1, max_depth),
        seen=set(),
    )


def _redact_value_bounded(
    value: Any,
    *,
    extra_secrets: Sequence[str],
    depth: int,
    max_depth: int,
    seen: set[int],
) -> Any:
    if depth > max_depth:
        return _DEPTH_PLACEHOLDER
    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in seen:
            return _CYCLE_PLACEHOLDER
        seen.add(obj_id)
        try:
            sanitized: dict[str, Any] = {}
            for raw_key, item in value.items():
                key_str = str(raw_key)
                if is_sensitive_key(key_str):
                    sanitized[key_str] = REDACTED_PLACEHOLDER
                else:
                    sanitized[key_str] = _redact_value_bounded(
                        item,
                        extra_secrets=extra_secrets,
                        depth=depth + 1,
                        max_depth=max_depth,
                        seen=seen,
                    )
            return sanitized
        finally:
            seen.remove(obj_id)
    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in seen:
            return _CYCLE_PLACEHOLDER
        seen.add(obj_id)
        try:
            return [
                _redact_value_bounded(
                    item,
                    extra_secrets=extra_secrets,
                    depth=depth + 1,
                    max_depth=max_depth,
                    seen=seen,
                )
                for item in value
            ]
        finally:
            seen.remove(obj_id)
    if isinstance(value, str):
        return redact_text(value, extra_secrets=extra_secrets)
    return value


def redact_exception(exc: BaseException, *, extra_secrets: Sequence[str] = ()) -> str:
    """Return a sanitized single-line diagnostic string for ``exc``."""
    raw = f"{type(exc).__name__}: {exc}"
    return redact_text(raw, extra_secrets=extra_secrets)
