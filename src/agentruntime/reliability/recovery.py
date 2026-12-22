"""Crash recovery planning, handler manifest verification, and safe resume (Stage 4)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from agentruntime.core.reconstruction import ReconstructedRun, reconstruct_run_context
from agentruntime.exceptions import HandlerCompatibilityError
from agentruntime.models.common import sha256_hex, utc_now
from agentruntime.models.events import EventType
from agentruntime.models.execution import TERMINAL_RUN_STATUSES, RunStatus, StepStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.reliability.reconciliation import (
    ReconciliationAdapter,
    ReconciliationStatus,
    reconcile_with_bounds,
)
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

_NO_SCHEMA_HASH = sha256_hex({"schema": None})


def _model_schema_hash(model: type[BaseModel] | None) -> str:
    if model is None:
        return _NO_SCHEMA_HASH
    return sha256_hex(model.model_json_schema())


@dataclass(frozen=True, slots=True)
class HandlerManifestEntry:
    """Explicit compatibility manifest for a single workflow step's handler.

    Note: Matching declared handler versions and Pydantic schema fingerprints
    prevents accidental mismatches across restarts, but does not cryptographically
    prove that arbitrary Python function bodies are unchanged.
    """

    step_id: str
    handler_kind: str
    handler_name: str
    handler_version: str
    input_schema_hash: str
    output_schema_hash: str
    side_effect_category: SideEffectCategory


@dataclass(frozen=True, slots=True)
class RecoveryStepDecision:
    """Recorded classification and recovery action for a single interrupted step."""

    step_id: str
    attempt_id: str | None
    classification: str
    action: str
    reason: str


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Summary returned by ``RecoveryManager.recover(run_id)``."""

    run_id: str
    previous_status: RunStatus
    resulting_status: RunStatus
    can_resume: bool
    retained_steps: tuple[str, ...]
    rescheduled_steps: tuple[str, ...]
    reconciled_steps: tuple[str, ...]
    blocked_unknown_steps: tuple[str, ...]
    decisions: tuple[RecoveryStepDecision, ...]


def build_handler_manifest(
    workflow: WorkflowDefinition,
    *,
    functions: FunctionRegistry,
    tools: ToolRegistry,
) -> tuple[HandlerManifestEntry, ...]:
    """Capture declared handler versions, schema hashes, and side-effect classes."""
    entries: list[HandlerManifestEntry] = []
    for step in workflow.steps:
        if step.type is StepType.FUNCTION:
            assert step.function is not None
            fn_entry = functions.get(step.function)
            entries.append(
                HandlerManifestEntry(
                    step_id=step.id,
                    handler_kind="function",
                    handler_name=fn_entry.name,
                    handler_version=fn_entry.version,
                    input_schema_hash=_model_schema_hash(fn_entry.input_model),
                    output_schema_hash=_model_schema_hash(fn_entry.output_model),
                    side_effect_category=fn_entry.side_effect,
                )
            )
        elif step.type is StepType.TOOL:
            assert step.tool is not None
            tool_entry = tools.get(step.tool)
            entries.append(
                HandlerManifestEntry(
                    step_id=step.id,
                    handler_kind="tool",
                    handler_name=tool_entry.name,
                    handler_version=tool_entry.version,
                    input_schema_hash=_model_schema_hash(tool_entry.input_model),
                    output_schema_hash=_model_schema_hash(tool_entry.output_model),
                    side_effect_category=tool_entry.side_effect,
                )
            )
    return tuple(entries)


def verify_handler_manifest(
    persisted: Mapping[str, HandlerManifestEntry],
    workflow: WorkflowDefinition,
    *,
    functions: FunctionRegistry,
    tools: ToolRegistry,
) -> dict[str, HandlerManifestEntry]:
    """Verify every required handler matches its persisted run manifest."""
    if not persisted:
        return {}

    current_by_step: dict[str, HandlerManifestEntry] = {}
    for step in workflow.steps:
        if step.id not in persisted:
            continue
        expected = persisted[step.id]
        if step.type is StepType.FUNCTION:
            assert step.function is not None
            if not functions.has(step.function):
                raise HandlerCompatibilityError(
                    f"Required function handler '{step.function}' for step '{step.id}' "
                    "is not registered.",
                    code="MISSING_HANDLER",
                    details={"step_id": step.id, "handler_name": step.function},
                )
            fn_entry = functions.get(step.function)
            actual = HandlerManifestEntry(
                step_id=step.id,
                handler_kind="function",
                handler_name=fn_entry.name,
                handler_version=fn_entry.version,
                input_schema_hash=_model_schema_hash(fn_entry.input_model),
                output_schema_hash=_model_schema_hash(fn_entry.output_model),
                side_effect_category=fn_entry.side_effect,
            )
        elif step.type is StepType.TOOL:
            assert step.tool is not None
            if not tools.has(step.tool):
                raise HandlerCompatibilityError(
                    f"Required tool handler '{step.tool}' for step '{step.id}' is not registered.",
                    code="MISSING_HANDLER",
                    details={"step_id": step.id, "handler_name": step.tool},
                )
            tool_entry = tools.get(step.tool)
            actual = HandlerManifestEntry(
                step_id=step.id,
                handler_kind="tool",
                handler_name=tool_entry.name,
                handler_version=tool_entry.version,
                input_schema_hash=_model_schema_hash(tool_entry.input_model),
                output_schema_hash=_model_schema_hash(tool_entry.output_model),
                side_effect_category=tool_entry.side_effect,
            )
        else:
            raise HandlerCompatibilityError(
                f"Unsupported step type '{step.type.value}' during recovery.",
                code="UNSUPPORTED_STEP_TYPE",
            )

        for field_name in (
            "handler_kind",
            "handler_name",
            "handler_version",
            "input_schema_hash",
            "output_schema_hash",
            "side_effect_category",
        ):
            if getattr(expected, field_name) != getattr(actual, field_name):
                raise HandlerCompatibilityError(
                    f"Handler incompatibility for step '{step.id}' ('{expected.handler_name}'): "
                    f"{field_name} changed from {getattr(expected, field_name)!r} to "
                    f"{getattr(actual, field_name)!r}.",
                    code="HANDLER_MANIFEST_MISMATCH",
                    details={
                        "step_id": step.id,
                        "handler_name": expected.handler_name,
                        "field": field_name,
                        "expected": str(getattr(expected, field_name)),
                        "actual": str(getattr(actual, field_name)),
                    },
                )
        current_by_step[step.id] = actual
    return current_by_step


def _step_side_effect(
    step: StepDefinition,
    *,
    manifest: Mapping[str, HandlerManifestEntry],
    functions: FunctionRegistry,
    tools: ToolRegistry,
) -> SideEffectCategory:
    if step.id in manifest:
        return manifest[step.id].side_effect_category
    if step.type is StepType.FUNCTION and step.function and functions.has(step.function):
        return functions.get(step.function).side_effect
    if step.type is StepType.TOOL and step.tool and tools.has(step.tool):
        return tools.get(step.tool).side_effect
    # Conservative fallback for unclassified handlers.
    return SideEffectCategory.NON_IDEMPOTENT


class RecoveryManager:
    """Performs explicit, validated crash recovery over persisted SQLite runs."""

    def __init__(
        self,
        persistence: SQLitePersistence,
        *,
        functions: FunctionRegistry,
        tools: ToolRegistry,
        reconcilers: Mapping[str, ReconciliationAdapter] | None = None,
    ) -> None:
        self._persistence = persistence
        self._functions = functions
        self._tools = tools
        self._reconcilers: dict[str, ReconciliationAdapter] = dict(reconcilers or {})

    async def list_interrupted_runs(self) -> list[str]:
        """Return run IDs that are non-terminal and require inspection or recovery."""
        interrupted: list[str] = []
        for status in (
            RunStatus.PENDING,
            RunStatus.RUNNING,
            RunStatus.WAITING_RECONCILIATION,
            RunStatus.CANCELLING,
        ):
            for rec in await self._persistence.runs.list_by_status(status):
                interrupted.append(rec.context.run_id)
        return interrupted

    async def recover(self, run_id: str) -> tuple[RecoveryReport, ReconstructedRun]:
        """Validate, classify, reconcile (where supported), and prepare ``run_id`` for resume."""
        reconstructed = await reconstruct_run_context(self._persistence, run_id)
        wf = reconstructed.context.workflow
        run_status = reconstructed.context.run_status
        corr_id = reconstructed.context.correlation_id

        # Terminal runs are never resumed as new executions.
        if run_status in TERMINAL_RUN_STATUSES:
            return (
                RecoveryReport(
                    run_id=run_id,
                    previous_status=run_status,
                    resulting_status=run_status,
                    can_resume=False,
                    retained_steps=reconstructed.retained_completed_steps,
                    rescheduled_steps=(),
                    reconciled_steps=(),
                    blocked_unknown_steps=(),
                    decisions=(),
                ),
                reconstructed,
            )

        manifest = await self._persistence.get_handler_manifest(run_id)
        try:
            verify_handler_manifest(
                manifest,
                wf,
                functions=self._functions,
                tools=self._tools,
            )
        except HandlerCompatibilityError as exc:
            await self._persistence.record_recovery_event(
                run_id=run_id,
                correlation_id=corr_id,
                event_type=EventType.RECOVERY_BLOCKED,
                payload={"reason": exc.message, "code": exc.code},
            )
            raise

        await self._persistence.record_recovery_event(
            run_id=run_id,
            correlation_id=corr_id,
            event_type=EventType.RECOVERY_REQUESTED,
            payload={"previous_status": run_status.value},
        )
        await self._persistence.record_recovery_event(
            run_id=run_id,
            correlation_id=corr_id,
            event_type=EventType.INTERRUPTED_RUN_DETECTED,
            payload={"interrupted_steps": list(reconstructed.interrupted_steps)},
        )
        await self._persistence.record_recovery_event(
            run_id=run_id,
            correlation_id=corr_id,
            event_type=EventType.RECOVERY_STARTED,
            payload={"retained_steps": list(reconstructed.retained_completed_steps)},
        )

        if reconstructed.validated_checkpoint is not None:
            await self._persistence.record_recovery_event(
                run_id=run_id,
                correlation_id=corr_id,
                event_type=EventType.CHECKPOINT_VALIDATED,
                payload={
                    "checkpoint_id": reconstructed.validated_checkpoint.checkpoint_id,
                    "event_sequence": reconstructed.validated_checkpoint.sequence,
                },
            )

        for sid in reconstructed.retained_completed_steps:
            await self._persistence.record_recovery_event(
                run_id=run_id,
                correlation_id=corr_id,
                event_type=EventType.STEP_RETAINED,
                step_id=sid,
                payload={"reason": "Already durably committed as succeeded."},
            )

        steps_by_id = {s.id: s for s in wf.steps}
        attempts_by_step: dict[str, list[Any]] = {}
        for att in reconstructed.inspection.attempts:
            attempts_by_step.setdefault(att.step_id, []).append(att)

        decisions: list[RecoveryStepDecision] = []
        rescheduled: list[str] = []
        reconciled: list[str] = []
        blocked_unknown: list[str] = []

        for step_id in reconstructed.interrupted_steps:
            step = steps_by_id[step_id]
            step_attempts = attempts_by_step.get(step_id, [])
            open_attempt = next(
                (a for a in reversed(step_attempts) if a.status is StepStatus.RUNNING),
                None,
            )
            attempt_id = open_attempt.attempt_id if open_attempt is not None else None
            side_effect = _step_side_effect(
                step,
                manifest=manifest,
                functions=self._functions,
                tools=self._tools,
            )
            handler_name = (
                (step.function or "") if step.type is StepType.FUNCTION else (step.tool or "")
            )

            await self._persistence.record_recovery_event(
                run_id=run_id,
                correlation_id=corr_id,
                event_type=EventType.ATTEMPT_CLASSIFIED,
                step_id=step_id,
                attempt_id=attempt_id,
                payload={"side_effect": side_effect.value},
            )

            if step.type is StepType.AGENT:
                # Agent sessions persist individual model calls, tool requests,
                # approvals, and budgets. Rescheduling lets AgentLoopRunner recover
                # conservatively without repeating committed decisions or tool calls.
                reason = (
                    "Agent session supports internal per-operation recovery; "
                    "committed model responses and tool results will be reused."
                )
                await self._persistence.reschedule_interrupted_step(
                    run_id=run_id,
                    correlation_id=corr_id,
                    step_id=step_id,
                    attempt_id=attempt_id,
                    classification="agent_session",
                    reason=reason,
                    timestamp=utc_now(),
                )
                rescheduled.append(step_id)
                decisions.append(
                    RecoveryStepDecision(
                        step_id=step_id,
                        attempt_id=attempt_id,
                        classification="agent_session",
                        action="reschedule_agent",
                        reason=reason,
                    )
                )
                continue

            if side_effect in {
                SideEffectCategory.PURE,
                SideEffectCategory.READ_ONLY,
                SideEffectCategory.IDEMPOTENT,
            }:
                # Enforce max_attempts across ALL started attempts, including recovery attempts.
                step_rec = reconstructed.context.step_executions[step_id]
                if step_rec.attempt_count >= step.retry_policy.max_attempts:
                    exhausted_reason = (
                        f"Attempt limit exhausted ({step_rec.attempt_count}/"
                        f"{step.retry_policy.max_attempts}) for '{step_id}'; "
                        "recovery will not bypass configured max_attempts."
                    )
                    await self._persistence.mark_step_unknown_outcome(
                        run_id=run_id,
                        correlation_id=corr_id,
                        step_id=step_id,
                        attempt_id=attempt_id,
                        classification=side_effect.value,
                        reason=exhausted_reason,
                    )
                    blocked_unknown.append(step_id)
                    decisions.append(
                        RecoveryStepDecision(
                            step_id=step_id,
                            attempt_id=attempt_id,
                            classification=side_effect.value,
                            action="attempts_exhausted",
                            reason=exhausted_reason,
                        )
                    )
                    continue

                if side_effect is SideEffectCategory.PURE:
                    reason = "Safe to re-execute pure function under recovery attempt."
                elif side_effect is SideEffectCategory.READ_ONLY:
                    reason = "Read-only operation allowed to re-execute; result may differ."
                else:
                    reason = (
                        "Cooperative idempotent operation allowed to re-execute with stable "
                        "logical_operation_id."
                    )
                await self._persistence.reschedule_interrupted_step(
                    run_id=run_id,
                    correlation_id=corr_id,
                    step_id=step_id,
                    attempt_id=attempt_id,
                    classification=side_effect.value,
                    reason=reason,
                    timestamp=utc_now(),
                )
                rescheduled.append(step_id)
                decisions.append(
                    RecoveryStepDecision(
                        step_id=step_id,
                        attempt_id=attempt_id,
                        classification=side_effect.value,
                        action="reschedule",
                        reason=reason,
                    )
                )
                continue

            # Check trusted reconciliation adapter for reconcilable/external operations.
            reconciler = self._reconcilers.get(handler_name)
            if side_effect is SideEffectCategory.RECONCILABLE and reconciler is not None:
                step_rec = reconstructed.context.step_executions[step_id]
                rec_result = await reconcile_with_bounds(
                    reconciler,
                    run_id=run_id,
                    step_id=step_id,
                    logical_operation_id=step_rec.logical_operation_id,
                    handler_name=handler_name,
                )
                if (
                    rec_result.status is ReconciliationStatus.APPLIED
                    and rec_result.output is not None
                ):
                    await self._persistence.reconcile_step_succeeded(
                        run_id=run_id,
                        correlation_id=corr_id,
                        step_id=step_id,
                        attempt_id=attempt_id,
                        output=rec_result.output,
                        reason=rec_result.reason or "Confirmed applied via reconciler.",
                    )
                    reconciled.append(step_id)
                    decisions.append(
                        RecoveryStepDecision(
                            step_id=step_id,
                            attempt_id=attempt_id,
                            classification=side_effect.value,
                            action="reconciled_succeeded",
                            reason=rec_result.reason or "Confirmed applied.",
                        )
                    )
                    continue
                if rec_result.status is ReconciliationStatus.NOT_APPLIED:
                    await self._persistence.reschedule_interrupted_step(
                        run_id=run_id,
                        correlation_id=corr_id,
                        step_id=step_id,
                        attempt_id=attempt_id,
                        classification=side_effect.value,
                        reason=rec_result.reason or "Confirmed not applied; safe to retry.",
                        timestamp=utc_now(),
                    )
                    rescheduled.append(step_id)
                    decisions.append(
                        RecoveryStepDecision(
                            step_id=step_id,
                            attempt_id=attempt_id,
                            classification=side_effect.value,
                            action="reschedule",
                            reason=rec_result.reason or "Confirmed not applied.",
                        )
                    )
                    continue
                if rec_result.status is ReconciliationStatus.PENDING:
                    await self._persistence.record_recovery_event(
                        run_id=run_id,
                        correlation_id=corr_id,
                        event_type=EventType.RECONCILIATION_PENDING,
                        step_id=step_id,
                        attempt_id=attempt_id,
                        payload={"reason": rec_result.reason or "External operation pending."},
                    )

            # Conservative fallback: never blindly retry non-idempotent or ambiguous effects.
            unknown_reason = (
                f"Interrupted {side_effect.value} operation '{handler_name}' cannot be "
                "safely retried without authoritative reconciliation."
            )
            await self._persistence.mark_step_unknown_outcome(
                run_id=run_id,
                correlation_id=corr_id,
                step_id=step_id,
                attempt_id=attempt_id,
                classification=side_effect.value,
                reason=unknown_reason,
            )
            blocked_unknown.append(step_id)
            decisions.append(
                RecoveryStepDecision(
                    step_id=step_id,
                    attempt_id=attempt_id,
                    classification=side_effect.value,
                    action="unknown_outcome",
                    reason=unknown_reason,
                )
            )

        # Also check for any steps already left in UNKNOWN_OUTCOME from a prior recovery.
        for step in wf.steps:
            if (
                reconstructed.context.step_executions[step.id].status is StepStatus.UNKNOWN_OUTCOME
                and step.id not in blocked_unknown
            ):
                blocked_unknown.append(step.id)

        if blocked_unknown:
            if run_status is RunStatus.RUNNING:
                await self._persistence.transition_run(
                    run_id=run_id,
                    correlation_id=corr_id,
                    target=RunStatus.WAITING_RECONCILIATION,
                    event_type=EventType.RUN_WAITING_RECONCILIATION,
                    payload={"unknown_steps": blocked_unknown},
                )
            await self._persistence.record_recovery_event(
                run_id=run_id,
                correlation_id=corr_id,
                event_type=EventType.RECOVERY_BLOCKED,
                payload={"unknown_steps": blocked_unknown},
            )
            refreshed = await reconstruct_run_context(self._persistence, run_id)
            return (
                RecoveryReport(
                    run_id=run_id,
                    previous_status=run_status,
                    resulting_status=refreshed.context.run_status,
                    can_resume=False,
                    retained_steps=refreshed.retained_completed_steps,
                    rescheduled_steps=tuple(rescheduled),
                    reconciled_steps=tuple(reconciled),
                    blocked_unknown_steps=tuple(blocked_unknown),
                    decisions=tuple(decisions),
                ),
                refreshed,
            )

        await self._persistence.record_recovery_event(
            run_id=run_id,
            correlation_id=corr_id,
            event_type=EventType.RECOVERY_COMPLETED,
            payload={
                "retained_steps": list(reconstructed.retained_completed_steps),
                "rescheduled_steps": rescheduled,
                "reconciled_steps": reconciled,
            },
        )
        refreshed = await reconstruct_run_context(self._persistence, run_id)
        return (
            RecoveryReport(
                run_id=run_id,
                previous_status=run_status,
                resulting_status=refreshed.context.run_status,
                can_resume=True,
                retained_steps=refreshed.retained_completed_steps,
                rescheduled_steps=tuple(rescheduled),
                reconciled_steps=tuple(reconciled),
                blocked_unknown_steps=(),
                decisions=tuple(decisions),
            ),
            refreshed,
        )
