"""Reconciliation contracts for interrupted external operations (Stage 4)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class ReconciliationStatus(StrEnum):
    """Outcome reported by a trusted reconciliation adapter."""

    APPLIED = "applied"
    NOT_APPLIED = "not_applied"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    """Authoritative external observation for a single logical operation."""

    status: ReconciliationStatus
    output: dict[str, Any] | None = None
    reason: str = ""


class ReconciliationAdapter(Protocol):
    """Trusted adapter capable of querying an external system by logical operation ID."""

    async def reconcile(
        self,
        *,
        run_id: str,
        step_id: str,
        logical_operation_id: str,
        handler_name: str,
    ) -> ReconciliationResult: ...
