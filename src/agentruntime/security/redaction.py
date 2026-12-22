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
    # Common API key prefixes (OpenAI/Anthropic/Google/AWS-like)
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # key=value or key: value for known secret names
    re.compile(
        r"(?i)((?:api[_-]?key|password|passwd|secret|access[_-]?token|refresh[_-]?token|"
        r"auth[_-]?token|client[_-]?secret)\s*[:=]\s*[\"']?)([^\s,;\"']+)"
    ),
)


def is_sensitive_key(key: str) -> bool:
    """Return True if ``key`` matches known credential or secret field names."""
    normalized = key.strip().lower()
    if normalized in SENSITIVE_KEY_NAMES:
        return True
    return any(sub in normalized for sub in _SENSITIVE_KEY_SUBSTRINGS)


def redact_text(text: str, *, extra_secrets: Sequence[str] = ()) -> str:
    """Redact credential-like tokens and explicit secret strings from ``text``."""
    result = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            result = result.replace(secret, REDACTED_PLACEHOLDER)

    for pattern in _TEXT_PATTERNS:
        if pattern.groups in {1, 2}:
            result = pattern.sub(rf"\1{REDACTED_PLACEHOLDER}", result)
        else:
            result = pattern.sub(REDACTED_PLACEHOLDER, result)
    return result


def redact_value(value: Any, *, extra_secrets: Sequence[str] = ()) -> Any:
    """Recursively redact sensitive keys and credential patterns in structured values."""
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for raw_key, item in value.items():
            key_str = str(raw_key)
            if is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED_PLACEHOLDER
            else:
                sanitized[key_str] = redact_value(item, extra_secrets=extra_secrets)
        return sanitized
    if isinstance(value, list):
        return [redact_value(item, extra_secrets=extra_secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, extra_secrets=extra_secrets) for item in value]
    if isinstance(value, str):
        return redact_text(value, extra_secrets=extra_secrets)
    return value


def redact_exception(exc: BaseException, *, extra_secrets: Sequence[str] = ()) -> str:
    """Return a sanitized single-line diagnostic string for ``exc``."""
    raw = f"{type(exc).__name__}: {exc}"
    return redact_text(raw, extra_secrets=extra_secrets)
