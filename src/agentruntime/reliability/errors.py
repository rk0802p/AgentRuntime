"""Typed error taxonomy and classification for reliability middleware (Stage 5).

Classification relies strictly on explicit exception types and structured fields,
never on brittle exception message string matching. A transient error hint never
independently authorizes retrying an unsafe external operation; final retry
eligibility always combines the classified error with the trusted side-effect
contract and retry policy.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from agentruntime.exceptions import (
    AgentRuntimeError,
    IdempotencyConflictError,
    InvalidStateTransitionError,
    WorkflowValidationError,
)
from agentruntime.models.tool import SideEffectCategory


class ErrorCategory(StrEnum):
    """Structured failure categories understood by the scheduler and retry engine."""

    TRANSIENT_TRANSPORT = "transient_transport"
    TEMPORARY_SERVICE = "temporary_service"
    RATE_LIMIT = "rate_limit"
    ATTEMPT_TIMEOUT = "attempt_timeout"
    OPERATION_DEADLINE_EXCEEDED = "operation_deadline_exceeded"
    WORKFLOW_DEADLINE_EXCEEDED = "workflow_deadline_exceeded"
    VALIDATION_FAILURE = "validation_failure"
    AUTHENTICATION_FAILURE = "authentication_failure"
    PERMISSION_DENIED = "permission_denied"
    HANDLER_FAILURE = "handler_failure"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    UNKNOWN_OUTCOME = "unknown_outcome"
    CANCELLATION_REQUESTED = "cancellation_requested"
    INVARIANT_VIOLATION = "invariant_violation"


DEFAULT_RETRYABLE_CATEGORIES: frozenset[ErrorCategory] = frozenset(
    {
        ErrorCategory.TRANSIENT_TRANSPORT,
        ErrorCategory.TEMPORARY_SERVICE,
        ErrorCategory.RATE_LIMIT,
        ErrorCategory.ATTEMPT_TIMEOUT,
    }
)


class CategorizedError(AgentRuntimeError):
    """Structured error raised by handlers or adapters with explicit reliability metadata."""

    def __init__(
        self,
        message: str,
        *,
        category: ErrorCategory,
        code: str | None = None,
        retry_after: str | int | float | None = None,
        outcome_unknown: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            code=code or category.value.upper(),
            details=details,
        )
        self.category = category
        self.retry_after = retry_after
        self.outcome_unknown = outcome_unknown


@dataclass(frozen=True, slots=True)
class ClassifiedError:
    """Normalized failure classification consumed by retry and recovery logic."""

    code: str
    category: ErrorCategory
    message: str
    retryable_hint: bool
    outcome_unknown: bool
    retry_after_raw: str | int | float | None = None
    retry_after_seconds: float | None = None
    retry_after_valid: bool = True
    attempt_id: str | None = None
    logical_operation_id: str | None = None


def is_side_effect_retry_safe(
    side_effect: SideEffectCategory,
    *,
    outcome_unknown: bool,
) -> bool:
    """Return True only when repeating the operation is permitted by its trusted contract."""
    if side_effect in {SideEffectCategory.PURE, SideEffectCategory.READ_ONLY}:
        return True
    if side_effect is SideEffectCategory.IDEMPOTENT:
        return True
    if side_effect is SideEffectCategory.RECONCILABLE:
        return not outcome_unknown
    # NON_IDEMPOTENT operations are never automatically retried.
    return False


def classify_exception(
    exc: BaseException,
    *,
    side_effect: SideEffectCategory = SideEffectCategory.PURE,
    attempt_id: str | None = None,
    logical_operation_id: str | None = None,
    code_override: str | None = None,
) -> ClassifiedError:
    """Classify an exception using explicit types only (never message substring heuristics)."""
    cause: BaseException | None = exc.__cause__
    target: BaseException = exc
    if isinstance(cause, CategorizedError):
        target = cause

    if isinstance(target, CategorizedError):
        cat = target.category
        explicit_retryable = getattr(target, "retryable", None)
        retryable_hint = cat in DEFAULT_RETRYABLE_CATEGORIES
        if isinstance(explicit_retryable, bool):
            retryable_hint = explicit_retryable and retryable_hint
        return ClassifiedError(
            code=code_override or target.code,
            category=cat,
            message=target.message,
            retryable_hint=retryable_hint,
            outcome_unknown=target.outcome_unknown
            or (
                cat is ErrorCategory.UNKNOWN_OUTCOME
                or (
                    cat is ErrorCategory.ATTEMPT_TIMEOUT
                    and side_effect
                    in {SideEffectCategory.NON_IDEMPOTENT, SideEffectCategory.RECONCILABLE}
                )
            ),
            retry_after_raw=target.retry_after,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    if isinstance(exc, asyncio.CancelledError):
        return ClassifiedError(
            code=code_override or "CANCELLED",
            category=ErrorCategory.CANCELLATION_REQUESTED,
            message="Execution was cancelled before completion.",
            retryable_hint=False,
            outcome_unknown=side_effect
            in {SideEffectCategory.NON_IDEMPOTENT, SideEffectCategory.RECONCILABLE},
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return ClassifiedError(
            code=code_override or "ATTEMPT_TIMEOUT",
            category=ErrorCategory.ATTEMPT_TIMEOUT,
            message=str(exc) or "Attempt exceeded configured timeout.",
            retryable_hint=True,
            outcome_unknown=side_effect
            in {SideEffectCategory.NON_IDEMPOTENT, SideEffectCategory.RECONCILABLE},
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    if isinstance(exc, IdempotencyConflictError):
        return ClassifiedError(
            code=code_override or exc.code,
            category=ErrorCategory.IDEMPOTENCY_CONFLICT,
            message=exc.message,
            retryable_hint=False,
            outcome_unknown=False,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    if isinstance(exc, WorkflowValidationError):
        return ClassifiedError(
            code=code_override or exc.code,
            category=ErrorCategory.VALIDATION_FAILURE,
            message=exc.message,
            retryable_hint=False,
            outcome_unknown=False,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    if isinstance(exc, InvalidStateTransitionError):
        return ClassifiedError(
            code=code_override or exc.code,
            category=ErrorCategory.INVARIANT_VIOLATION,
            message=exc.message,
            retryable_hint=False,
            outcome_unknown=False,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    if isinstance(exc, AgentRuntimeError):
        if exc.code in {
            "INVALID_INPUT_SCHEMA",
            "INVALID_OUTPUT_SCHEMA",
            "INVALID_OUTPUT_TYPE",
            "MISSING_REQUIRED_OUTPUT",
        }:
            return ClassifiedError(
                code=code_override or exc.code,
                category=ErrorCategory.VALIDATION_FAILURE,
                message=exc.message,
                retryable_hint=False,
                outcome_unknown=False,
                attempt_id=attempt_id,
                logical_operation_id=logical_operation_id,
            )
        return ClassifiedError(
            code=code_override or exc.code,
            category=ErrorCategory.HANDLER_FAILURE,
            message=exc.message,
            retryable_hint=False,
            outcome_unknown=False,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
        )

    return ClassifiedError(
        code=code_override or "UNEXPECTED_HANDLER_ERROR",
        category=ErrorCategory.HANDLER_FAILURE,
        message=f"{type(exc).__name__}: {exc}",
        retryable_hint=False,
        outcome_unknown=False,
        attempt_id=attempt_id,
        logical_operation_id=logical_operation_id,
    )
