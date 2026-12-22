"""Persistent human approval verification and trusted operator service."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from agentruntime.exceptions import ApprovalError
from agentruntime.models.approval import ApprovalRequest, ApprovalStatus
from agentruntime.models.common import utc_now

if TYPE_CHECKING:
    from agentruntime.persistence.repositories import (
        PersistedApprovalRecord,
        SQLitePersistence,
    )


def verify_approval_binding(
    approval: ApprovalRequest,
    *,
    run_id: str,
    step_run_id: str,
    logical_operation_id: str,
    tool_name: str,
    tool_version: str,
    argument_hash: str,
    policy_version: str,
    now: datetime | None = None,
) -> None:
    """Verify an ``ApprovalRequest`` exactly matches the operation about to execute.

    Raises ``ApprovalError`` on any mismatch, non-approved state, or expiry.
    """
    current_time = now if now is not None else utc_now()

    if approval.run_id != run_id:
        raise ApprovalError(
            "Approval belongs to a different run.",
            code="APPROVAL_RUN_MISMATCH",
            details={"expected": run_id, "actual": approval.run_id},
        )
    if approval.step_run_id != step_run_id:
        raise ApprovalError(
            "Approval belongs to a different step execution.",
            code="APPROVAL_STEP_MISMATCH",
            details={"expected": step_run_id, "actual": approval.step_run_id},
        )
    if approval.logical_operation_id != logical_operation_id:
        raise ApprovalError(
            "Approval belongs to a different logical operation.",
            code="APPROVAL_OPERATION_MISMATCH",
            details={"expected": logical_operation_id, "actual": approval.logical_operation_id},
        )
    if approval.tool_name != tool_name:
        raise ApprovalError(
            "Approval tool identity does not match requested tool.",
            code="APPROVAL_TOOL_MISMATCH",
            details={"expected": tool_name, "actual": approval.tool_name},
        )
    if approval.tool_version != tool_version:
        raise ApprovalError(
            "Approval tool version does not match registered handler version.",
            code="APPROVAL_VERSION_MISMATCH",
            details={"expected": tool_version, "actual": approval.tool_version},
        )
    if approval.argument_hash != argument_hash:
        raise ApprovalError(
            "Approval argument hash does not match current validated arguments.",
            code="APPROVAL_ARGUMENT_MISMATCH",
            details={"expected": argument_hash, "actual": approval.argument_hash},
        )
    if approval.policy_version != policy_version:
        raise ApprovalError(
            "Approval was granted under a different security policy version.",
            code="APPROVAL_POLICY_MISMATCH",
            details={"expected": policy_version, "actual": approval.policy_version},
        )
    if approval.status is not ApprovalStatus.APPROVED:
        raise ApprovalError(
            f"Approval is in status '{approval.status.value}', not 'approved'.",
            code=f"APPROVAL_{approval.status.value.upper()}",
            details={"approval_id": approval.approval_id, "status": approval.status.value},
        )
    if current_time >= approval.expires_at:
        raise ApprovalError(
            f"Approval '{approval.approval_id}' expired at {approval.expires_at.isoformat()}.",
            code="APPROVAL_EXPIRED",
            details={
                "approval_id": approval.approval_id,
                "expires_at": approval.expires_at.isoformat(),
            },
        )


class ApprovalService:
    """Trusted local operator service for persistent human approval gates.

    Operator decision methods (``approve``, ``reject``) MUST NOT be exposed as
    ordinary model-accessible tools.
    """

    def __init__(self, persistence: SQLitePersistence) -> None:
        self._persistence = persistence

    async def list_pending(self, *, run_id: str | None = None) -> list[PersistedApprovalRecord]:
        """List approval requests currently in ``REQUESTED`` state."""
        return await self._persistence.list_pending_approvals(run_id=run_id)

    async def get(self, approval_id: str) -> PersistedApprovalRecord | None:
        """Inspect a single persisted approval request by ID."""
        return await self._persistence.get_approval_request(approval_id)

    async def approve(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
        now: datetime | None = None,
    ) -> PersistedApprovalRecord:
        """Atomically approve a pending request if it has not expired."""
        return await self._persistence.decide_approval_atomic(
            approval_id=approval_id,
            decision=ApprovalStatus.APPROVED,
            decided_by=decided_by,
            decision_note=note,
            now=now if now is not None else utc_now(),
        )

    async def reject(
        self,
        approval_id: str,
        *,
        decided_by: str,
        note: str | None = None,
        now: datetime | None = None,
    ) -> PersistedApprovalRecord:
        """Atomically reject a pending request and fail its waiting step."""
        return await self._persistence.decide_approval_atomic(
            approval_id=approval_id,
            decision=ApprovalStatus.REJECTED,
            decided_by=decided_by,
            decision_note=note,
            now=now if now is not None else utc_now(),
        )

    async def expire_due(self, *, now: datetime | None = None) -> int:
        """Mark all overdue ``REQUESTED`` approvals as ``EXPIRED``."""
        return await self._persistence.expire_due_approvals(
            now=now if now is not None else utc_now()
        )
