"""Public exception hierarchy for the AgentRuntime Python SDK."""

from __future__ import annotations

from typing import Any

from agentruntime.application.service import ResourceNotFoundError
from agentruntime.exceptions import (
    AgentRuntimeError,
    ApprovalError,
    BudgetError,
    DatabaseOwnershipError,
    IdempotencyConflictError,
    InvalidStateTransitionError,
    PersistenceError,
    PolicyError,
    RecoveryError,
    WorkflowValidationError,
)


class OptionalDependencyError(AgentRuntimeError):
    """Raised when an optional extra (e.g. ``cli``, ``api``, ``mcp``, ``otel``) is missing."""

    def __init__(
        self,
        message: str,
        *,
        extra: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged = dict(details) if details is not None else {}
        merged.setdefault("extra", extra)
        merged.setdefault("install_hint", f"pip install agentruntime[{extra}]")
        super().__init__(message, code="OPTIONAL_DEPENDENCY_MISSING", details=merged)


__all__ = [
    "AgentRuntimeError",
    "ApprovalError",
    "BudgetError",
    "DatabaseOwnershipError",
    "IdempotencyConflictError",
    "InvalidStateTransitionError",
    "OptionalDependencyError",
    "PersistenceError",
    "PolicyError",
    "RecoveryError",
    "ResourceNotFoundError",
    "WorkflowValidationError",
]
