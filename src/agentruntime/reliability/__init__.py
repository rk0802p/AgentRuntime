"""Crash recovery, reconciliation, error classification, and retry middleware.

Note: ``recovery`` is imported lazily via ``__getattr__`` to avoid circular
imports when callers import ``agentruntime.persistence`` before
``agentruntime.core``.
"""

from __future__ import annotations

from typing import Any

from agentruntime.reliability.errors import (
    DEFAULT_RETRYABLE_CATEGORIES,
    CategorizedError,
    ClassifiedError,
    ErrorCategory,
    classify_exception,
    is_side_effect_retry_safe,
)
from agentruntime.reliability.reconciliation import (
    ReconciliationAdapter,
    ReconciliationResult,
    ReconciliationStatus,
    reconcile_with_bounds,
)
from agentruntime.reliability.retry import (
    BackoffDecision,
    Clock,
    DefaultRandomSource,
    RandomSource,
    RetryAfterParseResult,
    RetryDecision,
    SystemClock,
    compute_backoff_delay,
    evaluate_retry_policy,
    parse_retry_after,
)

__all__ = [
    "DEFAULT_RETRYABLE_CATEGORIES",
    "BackoffDecision",
    "CategorizedError",
    "ClassifiedError",
    "Clock",
    "DefaultRandomSource",
    "ErrorCategory",
    "HandlerManifestEntry",
    "RandomSource",
    "ReconciliationAdapter",
    "ReconciliationResult",
    "ReconciliationStatus",
    "RecoveryManager",
    "RecoveryReport",
    "RecoveryStepDecision",
    "RetryAfterParseResult",
    "RetryDecision",
    "SystemClock",
    "build_handler_manifest",
    "classify_exception",
    "compute_backoff_delay",
    "evaluate_retry_policy",
    "is_side_effect_retry_safe",
    "parse_retry_after",
    "reconcile_with_bounds",
    "verify_handler_manifest",
]

_LAZY_RECOVERY_EXPORTS = frozenset(
    {
        "HandlerManifestEntry",
        "RecoveryManager",
        "RecoveryReport",
        "RecoveryStepDecision",
        "build_handler_manifest",
        "verify_handler_manifest",
    }
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_RECOVERY_EXPORTS:
        from agentruntime.reliability import recovery as _recovery

        return getattr(_recovery, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
