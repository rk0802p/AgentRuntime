"""Structured domain exceptions for AgentRuntime."""

from __future__ import annotations

from typing import Any


class AgentRuntimeError(Exception):
    """Base exception for all AgentRuntime domain errors."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "RUNTIME_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details: dict[str, Any] = dict(details) if details is not None else {}

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class WorkflowValidationError(AgentRuntimeError):
    """Raised when a workflow definition fails structural or registry validation."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "WORKFLOW_VALIDATION_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class InvalidStateTransitionError(AgentRuntimeError):
    """Raised when a run, step, or approval attempts a forbidden state transition."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_STATE_TRANSITION",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class ContractError(AgentRuntimeError):
    """Raised when an execution contract invariant or integrity check fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "CONTRACT_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class BudgetError(AgentRuntimeError):
    """Raised when an execution exceeds a configured runtime budget."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "BUDGET_EXCEEDED",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class PolicyError(AgentRuntimeError):
    """Raised when a tool invocation violates runtime security policies."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "POLICY_DENIED",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class ApprovalError(AgentRuntimeError):
    """Raised when an approval binding, status, or expiry check fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "APPROVAL_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class PersistenceError(AgentRuntimeError):
    """Raised when a durable storage operation or constraint check fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "PERSISTENCE_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class DatabaseOwnershipError(PersistenceError):
    """Raised when another executor already owns the SQLite database."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "DATABASE_OWNERSHIP_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class MigrationError(PersistenceError):
    """Raised when schema migrations fail or encounter an unsupported version."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MIGRATION_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class CheckpointIntegrityError(PersistenceError):
    """Raised when a persisted checkpoint fails checksum or schema verification."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "CHECKPOINT_INTEGRITY_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class RecoveryError(AgentRuntimeError):
    """Raised when crash recovery or state reconstruction cannot proceed safely."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "RECOVERY_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class HandlerCompatibilityError(RecoveryError):
    """Raised when a required handler is missing or incompatible with a run manifest."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "HANDLER_INCOMPATIBLE",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)


class IdempotencyConflictError(AgentRuntimeError):
    """Raised when an idempotency key is reused with a conflicting request fingerprint."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "IDEMPOTENCY_CONFLICT",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details)
