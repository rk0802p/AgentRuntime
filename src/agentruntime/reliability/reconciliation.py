"""Reconciliation contracts for interrupted and ambiguous external operations."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class ReconciliationStatus(StrEnum):
    """Outcome reported by a trusted reconciliation adapter."""

    APPLIED = "applied"
    NOT_APPLIED = "not_applied"
    PENDING = "pending"
    UNKNOWN = "unknown"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    """Authoritative external observation for a single logical operation."""

    status: ReconciliationStatus
    output: dict[str, Any] | None = None
    reason: str = ""
    evidence: dict[str, Any] | None = None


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


async def reconcile_with_bounds(
    adapter: ReconciliationAdapter,
    *,
    run_id: str,
    step_id: str,
    logical_operation_id: str,
    handler_name: str,
    timeout_seconds: float = 5.0,
    max_attempts: int = 2,
) -> ReconciliationResult:
    """Query a reconciliation adapter with bounded attempts and timeout.

    Timeouts and unavailable endpoints never imply ``NOT_APPLIED``; they are
    conservatively reported as ``UNAVAILABLE``.
    """
    last_error = ""
    attempts = max(1, max_attempts)
    for _ in range(attempts):
        try:
            result = await asyncio.wait_for(
                adapter.reconcile(
                    run_id=run_id,
                    step_id=step_id,
                    logical_operation_id=logical_operation_id,
                    handler_name=handler_name,
                ),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            last_error = f"Reconciliation timed out after {timeout_seconds}s."
            continue
        except Exception as exc:
            last_error = f"Reconciliation adapter error: {type(exc).__name__}: {exc}"
            continue
        if result.status is not ReconciliationStatus.UNAVAILABLE:
            return result
        last_error = result.reason or "Reconciliation endpoint unavailable."

    return ReconciliationResult(
        status=ReconciliationStatus.UNAVAILABLE,
        reason=last_error or "Reconciliation endpoint unavailable.",
    )
