"""Consistent API error envelope and domain-exception HTTP status mapping."""

from __future__ import annotations

from typing import Any

from agentruntime.api.auth import ApiAuthError
from agentruntime.application.service import ResourceNotFoundError
from agentruntime.exceptions import (
    AgentRuntimeError,
    ApprovalError,
    DatabaseOwnershipError,
    IdempotencyConflictError,
    InvalidStateTransitionError,
    PersistenceError,
    PolicyError,
    RecoveryError,
    WorkflowValidationError,
)


def error_envelope(code: str, message: str, request_id: str) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "request_id": request_id,
        }
    }


def map_exception_to_http(exc: AgentRuntimeError) -> tuple[int, str, str]:
    """Map domain exceptions to ``(http_status, error_code, safe_message)``."""
    if isinstance(exc, ApiAuthError):
        return (exc.status_code, exc.code, exc.message)
    if isinstance(exc, ResourceNotFoundError):
        return (404, exc.code, exc.message)
    if isinstance(exc, (IdempotencyConflictError, DatabaseOwnershipError)):
        return (409, exc.code, exc.message)
    if isinstance(exc, InvalidStateTransitionError):
        return (409, exc.code, exc.message)
    if isinstance(exc, (PolicyError, ApprovalError)):
        return (403, exc.code, exc.message)
    if isinstance(exc, WorkflowValidationError):
        return (400, exc.code, exc.message)
    if isinstance(exc, RecoveryError):
        if exc.code in {"RUN_ALREADY_TERMINAL", "RECOVERY_BLOCKED"}:
            return (409, exc.code, exc.message)
        return (503, exc.code, exc.message)
    if isinstance(exc, PersistenceError):
        if exc.code == "DATABASE_NOT_FOUND":
            return (404, exc.code, exc.message)
        return (503, exc.code, exc.message)
    if exc.code == "RUN_ALREADY_ACTIVE":
        return (409, exc.code, exc.message)
    if exc.code == "ENGINE_BUSY":
        return (503, exc.code, exc.message)
    return (400, exc.code, exc.message)
