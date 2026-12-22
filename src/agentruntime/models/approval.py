"""Human-in-the-loop approval contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    SemVer,
    Sha256Hex,
    UtcDatetime,
)

PolicyVersionKey = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=256,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]*$",
    ),
]


class ApprovalStatus(StrEnum):
    """Lifecycle states for a persistent human approval request."""

    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


TERMINAL_APPROVAL_STATUSES: frozenset[ApprovalStatus] = frozenset(
    {
        ApprovalStatus.APPROVED,
        ApprovalStatus.REJECTED,
        ApprovalStatus.EXPIRED,
        ApprovalStatus.CANCELLED,
    }
)


class ApprovalRequest(FrozenContract):
    """Human approval request tightly bound to a specific operation and arguments."""

    approval_id: Identifier
    run_id: Identifier
    step_run_id: Identifier
    logical_operation_id: Identifier
    tool_name: Identifier
    tool_version: SemVer
    argument_hash: Sha256Hex
    policy_version: PolicyVersionKey
    status: ApprovalStatus = ApprovalStatus.REQUESTED
    reason: str = Field(default="", max_length=1000)
    requested_at: UtcDatetime
    expires_at: UtcDatetime
    decided_at: UtcDatetime | None = None
    decided_by: str | None = Field(default=None, max_length=256)
    decision_note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _validate_approval_lifecycle(self) -> Self:
        if self.expires_at <= self.requested_at:
            raise ValueError("expires_at must be strictly after requested_at.")
        if self.status in {ApprovalStatus.APPROVED, ApprovalStatus.REJECTED}:
            if self.decided_at is None:
                raise ValueError(f"decided_at is required when status is {self.status.value}.")
            if self.decided_at < self.requested_at:
                raise ValueError("decided_at must be >= requested_at.")
        if self.status is ApprovalStatus.REQUESTED and self.decided_at is not None:
            raise ValueError("decided_at cannot be set while status is REQUESTED.")
        return self
