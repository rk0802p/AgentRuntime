"""Dependency-aware asynchronous DAG scheduler with bounded concurrency and retries."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from agentruntime.core.agent_loop import AgentLoopRunner, AgentWaitingApproval
from agentruntime.core.context import ExecutionResult, InMemoryRunContext, StepErrorRecord
from agentruntime.exceptions import ApprovalError, PolicyError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.common import canonical_json, deep_thaw, sha256_hex
from agentruntime.models.events import EventType
from agentruntime.models.execution import RunStatus, StepAttempt, StepStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ApprovalRequirement,
    JoinPolicy,
    StepDefinition,
    StepType,
)
from agentruntime.reliability.errors import (
    ErrorCategory,
    classify_exception,
)
from agentruntime.reliability.retry import (
    Clock,
    DefaultRandomSource,
    RandomSource,
    SystemClock,
    evaluate_retry_policy,
)
from agentruntime.security.approvals import verify_approval_binding
from agentruntime.security.evaluator import AuthorizationRequest, PolicyEvaluator
from agentruntime.security.permissions import build_redacted_summary, validate_result_size
from agentruntime.security.policies import PolicyDecision, SecurityPolicy, default_deny_policy
from agentruntime.security.redaction import redact_text
from agentruntime.tools.registry import (
    FunctionRegistry,
    HandlerExecutionError,
    ToolRegistry,
    invoke_registered_handler,
)

if TYPE_CHECKING:
    from agentruntime.persistence.repositories import SQLitePersistence
    from agentruntime.providers.registry import ProviderRegistry


class DAGScheduler:
    """Executes a validated deterministic DAG with bounded ``asyncio`` concurrency.

    Guarantees within a single run:
    - No step runs before all declared dependencies succeed.
    - Concurrency never exceeds the configured ``max_concurrency``.
    - Inactive retry waits never occupy active handler execution slots.
    - All started attempts (including retries and recovery) count against ``max_attempts``.
    - Deadlines are persisted as absolute UTC timestamps and never reset on recovery.
    - Failed steps skip their transitive downstream dependents while unrelated
      independent branches continue and retain their outputs.
    - No busy-looping while awaiting active tasks or scheduled retries.
    """

    def __init__(
        self,
        *,
        function_registry: FunctionRegistry,
        tool_registry: ToolRegistry,
        max_concurrency: int = 4,
        persistence: SQLitePersistence | None = None,
        clock: Clock | None = None,
        rng: RandomSource | None = None,
        security_policy: SecurityPolicy | None = None,
        extra_secrets: Sequence[str] = (),
        provider_registry: ProviderRegistry | None = None,
        agent_fault_hook: Callable[[str], None] | None = None,
        observability: Any | None = None,
        global_semaphore: asyncio.Semaphore | None = None,
        global_tool_semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        self._functions = function_registry
        self._tools = tool_registry
        self._max_concurrency = max_concurrency
        self._global_semaphore = global_semaphore
        self._global_tool_semaphore = global_tool_semaphore
        self._persistence = persistence
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._rng: RandomSource = rng if rng is not None else DefaultRandomSource()
        self._policy: SecurityPolicy = (
            security_policy if security_policy is not None else default_deny_policy()
        )
        self._evaluator = PolicyEvaluator(self._policy)
        self._extra_secrets: tuple[str, ...] = tuple(extra_secrets)
        self._providers = provider_registry
        self._agent_fault_hook = agent_fault_hook
        self._observability = observability

    def _get_step_metadata(
        self,
        step: StepDefinition,
    ) -> tuple[str, str, SideEffectCategory]:
        if step.type is StepType.FUNCTION:
            assert step.function is not None
            entry = self._functions.get(step.function)
            return entry.name, entry.version, entry.side_effect
        if step.type is StepType.TOOL:
            assert step.tool is not None
            tool_entry = self._tools.get(step.tool)
            return tool_entry.name, tool_entry.version, tool_entry.side_effect
        if (
            step.type is StepType.AGENT
            and step.provider is not None
            and self._providers is not None
        ):
            prov_entry = self._providers.get(step.provider)
            return prov_entry.name, prov_entry.version, SideEffectCategory.NON_IDEMPOTENT
        return "", "0.0.0", SideEffectCategory.NON_IDEMPOTENT

    def _build_step_arguments(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = ctx.get_initial_inputs_copy()
        arguments.update(deep_thaw(step.inputs))

        for dep in step.depends_on:
            if dep.required_output is not None:
                upstream_out = ctx.outputs.get(dep.step_id)
                if upstream_out is None or dep.required_output not in upstream_out:
                    raise HandlerExecutionError(
                        f"Step '{step.id}' requires output '{dep.required_output}' from "
                        f"'{dep.step_id}', which was not produced.",
                        code="MISSING_REQUIRED_OUTPUT",
                        details={
                            "step_id": step.id,
                            "upstream_step_id": dep.step_id,
                            "output_key": dep.required_output,
                        },
                    )

        for input_name, ref in step.input_refs.items():
            upstream_out = ctx.outputs.get(ref.step_id)
            if upstream_out is None or ref.output_key not in upstream_out:
                raise HandlerExecutionError(
                    f"Step '{step.id}' input '{input_name}' references missing output "
                    f"'{ref.output_key}' from step '{ref.step_id}'.",
                    code="MISSING_REQUIRED_OUTPUT",
                    details={
                        "step_id": step.id,
                        "input_name": input_name,
                        "upstream_step_id": ref.step_id,
                        "output_key": ref.output_key,
                    },
                )
            arguments[input_name] = deep_thaw(upstream_out[ref.output_key])

        return arguments

    def _compute_effective_timeout(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        *,
        now: datetime,
    ) -> float | None:
        candidates: list[float] = []
        if step.retry_policy.attempt_timeout_seconds is not None:
            candidates.append(step.retry_policy.attempt_timeout_seconds)
        if step.timeout_seconds is not None:
            candidates.append(step.timeout_seconds)
        op_deadline = ctx.step_operation_deadlines.get(step.id)
        if op_deadline is not None:
            candidates.append((op_deadline - now).total_seconds())
        wf_deadline = ctx.run_context.deadline_at
        if wf_deadline is not None:
            candidates.append((wf_deadline - now).total_seconds())
        return min(candidates) if candidates else None

    async def _ensure_step_deadlines(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
    ) -> tuple[datetime | None, datetime | None]:
        wf_deadline = ctx.run_context.deadline_at
        op_deadline = ctx.step_operation_deadlines.get(step.id)
        if op_deadline is None and step.retry_policy.operation_timeout_seconds is not None:
            op_deadline = self._clock.now() + timedelta(
                seconds=step.retry_policy.operation_timeout_seconds
            )
            if wf_deadline is not None and op_deadline > wf_deadline:
                op_deadline = wf_deadline
            ctx.step_operation_deadlines[step.id] = op_deadline
        if self._persistence is not None:
            step_exec = ctx.step_executions[step.id]
            saved = await self._persistence.save_step_deadlines(
                step_run_id=step_exec.step_run_id,
                run_id=ctx.run_id,
                step_id=step.id,
                operation_deadline_at=op_deadline,
                workflow_deadline_at=wf_deadline,
            )
            op_deadline = saved.operation_deadline_at
            ctx.step_operation_deadlines[step.id] = op_deadline
            if saved.workflow_deadline_at is not None:
                wf_deadline = saved.workflow_deadline_at
        return op_deadline, wf_deadline

    async def _run_step_with_slot(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        attempt: StepAttempt,
        *,
        effective_timeout: float | None,
        max_result_bytes: int | None = None,
    ) -> dict[str, Any] | AgentWaitingApproval:
        if self._global_semaphore is None:
            return await self._run_step(
                step,
                ctx,
                attempt,
                effective_timeout=effective_timeout,
                max_result_bytes=max_result_bytes,
            )
        async with self._global_semaphore:
            # Re-check cancellation and recompute remaining deadline after queueing
            # for a global execution slot so expired/cancelled steps are never dispatched.
            if await self._check_cancellation(ctx):
                raise asyncio.CancelledError("Cancellation requested while waiting for slot.")
            recomputed_timeout = self._compute_effective_timeout(
                step,
                ctx,
                now=self._clock.now(),
            )
            if recomputed_timeout is not None and recomputed_timeout <= 0.0:
                op_deadline = ctx.step_operation_deadlines.get(step.id)
                now = self._clock.now()
                code = (
                    "OPERATION_DEADLINE_EXCEEDED"
                    if (op_deadline is not None and now >= op_deadline)
                    else "WORKFLOW_DEADLINE_EXCEEDED"
                )
                raise HandlerExecutionError(
                    "Deadline exceeded while waiting for execution slot.",
                    code=code,
                    details={"step_id": step.id, "pre_dispatch": True},
                )
            return await self._run_step(
                step,
                ctx,
                attempt,
                effective_timeout=recomputed_timeout,
                max_result_bytes=max_result_bytes,
            )

    async def _run_step(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        attempt: StepAttempt,
        *,
        effective_timeout: float | None,
        max_result_bytes: int | None = None,
    ) -> dict[str, Any] | AgentWaitingApproval:
        arguments = self._build_step_arguments(step, ctx)
        if step.type is StepType.AGENT:
            if self._providers is None:
                raise HandlerExecutionError(
                    f"Agent step '{step.id}' requires a configured ProviderRegistry.",
                    code="PROVIDER_REGISTRY_MISSING",
                )
            runner = AgentLoopRunner(
                provider_registry=self._providers,
                tool_registry=self._tools,
                security_policy=self._policy,
                persistence=self._persistence,
                clock=self._clock,
                extra_secrets=self._extra_secrets,
                fault_hook=self._agent_fault_hook,
                observability=self._observability,
                global_tool_semaphore=self._global_tool_semaphore,
            )
            if self._observability is not None and self._observability.config.enabled:
                with self._observability.tracer.span(
                    "agentruntime.step",
                    attributes={
                        "agentruntime.run_id": ctx.run_id,
                        "agentruntime.step_id": step.id,
                        "agentruntime.step_type": step.type.value,
                        "agentruntime.attempt_id": attempt.attempt_id,
                    },
                ):
                    return await runner.execute(
                        step=step,
                        ctx=ctx,
                        attempt=attempt,
                        arguments=arguments,
                        effective_timeout=effective_timeout,
                    )
            return await runner.execute(
                step=step,
                ctx=ctx,
                attempt=attempt,
                arguments=arguments,
                effective_timeout=effective_timeout,
            )
        handler_name, handler_version, side_effect = self._get_step_metadata(step)
        external_key: str | None = (
            attempt.logical_operation_id
            if side_effect in {SideEffectCategory.IDEMPOTENT, SideEffectCategory.RECONCILABLE}
            else None
        )

        # Propagate stable idempotency key to cooperative external tools when compatible.
        if step.type is StepType.TOOL and external_key is not None:
            assert step.tool is not None
            tool_entry = self._tools.get(step.tool)
            accepts_key = (
                tool_entry.input_model is None
                or "idempotency_key" in tool_entry.input_model.model_fields
            )
            if accepts_key and "idempotency_key" not in arguments:
                arguments["idempotency_key"] = external_key

        request_fp = sha256_hex(
            {
                "handler_name": handler_name,
                "handler_version": handler_version,
                "arguments": arguments,
            }
        )
        if self._persistence is not None:
            step_exec = ctx.step_executions[step.id]
            await self._persistence.record_operation_dispatch(
                logical_operation_id=step_exec.logical_operation_id,
                run_id=ctx.run_id,
                step_run_id=step_exec.step_run_id,
                step_id=step.id,
                handler_name=handler_name,
                handler_version=handler_version,
                request_fingerprint=request_fp,
                side_effect_category=side_effect.value,
                external_idempotency_key=external_key,
            )

        if step.type is StepType.FUNCTION:
            assert step.function is not None
            entry = self._functions.get(step.function)
            coro = invoke_registered_handler(
                name=entry.name,
                handler=entry.handler,
                is_async=entry.is_async,
                arguments=arguments,
                input_model=entry.input_model,
                output_model=entry.output_model,
            )
        elif step.type is StepType.TOOL:
            assert step.tool is not None
            tool_entry = self._tools.get(step.tool)
            coro = invoke_registered_handler(
                name=tool_entry.name,
                handler=tool_entry.handler,
                is_async=tool_entry.is_async,
                arguments=arguments,
                input_model=tool_entry.input_model,
                output_model=tool_entry.output_model,
            )
        else:
            raise HandlerExecutionError(
                f"Unsupported step type '{step.type.value}' in deterministic scheduler.",
                code="UNSUPPORTED_STEP_TYPE",
                details={"step_id": step.id, "step_type": step.type.value},
            )

        obs = self._observability
        if obs is not None and obs.config.enabled:
            obs.metrics.increment("attempts", attributes={"step_type": step.type.value})
            with (
                obs.tracer.span(
                    "agentruntime.step",
                    attributes={
                        "agentruntime.run_id": ctx.run_id,
                        "agentruntime.step_id": step.id,
                        "agentruntime.step_type": step.type.value,
                    },
                ),
                obs.tracer.span(
                    "agentruntime.attempt",
                    attributes={
                        "agentruntime.run_id": ctx.run_id,
                        "agentruntime.step_id": step.id,
                        "agentruntime.attempt_id": attempt.attempt_id,
                        "agentruntime.attempt_number": attempt.attempt_number,
                        "agentruntime.logical_operation_id": attempt.logical_operation_id,
                    },
                ),
            ):
                if effective_timeout is not None:
                    if effective_timeout <= 0.0:
                        raise TimeoutError("Remaining operation/workflow deadline exceeded.")
                    result = await asyncio.wait_for(coro, timeout=effective_timeout)
                else:
                    result = await coro
        else:
            if effective_timeout is not None:
                if effective_timeout <= 0.0:
                    raise TimeoutError("Remaining operation/workflow deadline exceeded.")
                result = await asyncio.wait_for(coro, timeout=effective_timeout)
            else:
                result = await coro
        limit_bytes = (
            max_result_bytes if max_result_bytes is not None else self._policy.max_result_bytes
        )
        try:
            validate_result_size(result, limit_bytes)
        except PolicyError as exc:
            raise HandlerExecutionError(
                exc.message,
                code=exc.code,
                details=exc.details,
            ) from exc
        return result

    async def _transition_run(
        self,
        ctx: InMemoryRunContext,
        target: RunStatus,
        *,
        event_type: EventType,
        payload: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.transition_run(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                target=target,
                event_type=event_type,
                payload=payload,
                error_code=error_code,
                error_message=error_message,
            )
        ctx.transition_run_status(
            target,
            event_type=event_type,
            payload=payload,
            committed_event=committed,
        )

    async def _mark_step_skipped(
        self,
        ctx: InMemoryRunContext,
        step_id: str,
        *,
        reason: str,
        skip_cause: str = "dependency_blocked",
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.mark_step_skipped(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                reason=reason,
                skip_cause=skip_cause,
            )
        ctx.mark_step_skipped(
            step_id,
            reason=reason,
            skip_cause=skip_cause,
            committed_event=committed,
        )

    async def _mark_step_ready(self, ctx: InMemoryRunContext, step_id: str) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.mark_step_ready(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
            )
        ctx.mark_step_ready(step_id, committed_event=committed)

    async def _start_step_attempt(self, ctx: InMemoryRunContext, step_id: str) -> StepAttempt:
        attempt = ctx.prepare_step_attempt(step_id)
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.start_step_attempt(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                attempt=attempt,
            )
        return ctx.start_step_attempt(step_id, attempt=attempt, committed_event=committed)

    async def _complete_step_succeeded(
        self,
        ctx: InMemoryRunContext,
        step_id: str,
        attempt: StepAttempt,
        output: dict[str, Any],
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.complete_step_succeeded(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                attempt=attempt,
                output=output,
            )
            step_exec = ctx.step_executions[step_id]
            await self._persistence.record_operation_outcome(
                logical_operation_id=step_exec.logical_operation_id,
                dispatch_state="succeeded",
                output_ref=f"sqlite:step_runs:{step_exec.step_run_id}",
            )
        ctx.complete_step_attempt_succeeded(
            step_id,
            attempt,
            output,
            committed_event=committed,
        )

    async def _complete_step_failed(
        self,
        ctx: InMemoryRunContext,
        step_id: str,
        attempt: StepAttempt,
        *,
        error_code: str,
        error_message: str,
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.complete_step_failed(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                attempt=attempt,
                error_code=error_code,
                error_message=error_message,
            )
            step_exec = ctx.step_executions[step_id]
            await self._persistence.record_operation_outcome(
                logical_operation_id=step_exec.logical_operation_id,
                dispatch_state="failed",
                outcome_evidence={"error_code": error_code, "error_message": error_message},
            )
        ctx.complete_step_attempt_failed(
            step_id,
            attempt,
            error_code=error_code,
            error_message=error_message,
            committed_event=committed,
        )

    async def _mark_step_unknown_outcome(
        self,
        ctx: InMemoryRunContext,
        step_id: str,
        attempt: StepAttempt,
        *,
        classification: str,
        reason: str,
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.mark_step_unknown_outcome(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                attempt_id=attempt.attempt_id,
                classification=classification,
                reason=reason,
            )
            step_exec = ctx.step_executions[step_id]
            await self._persistence.record_operation_outcome(
                logical_operation_id=step_exec.logical_operation_id,
                dispatch_state="unknown",
                outcome_evidence={"reason": reason, "classification": classification},
            )
        ctx.mark_step_unknown_outcome(
            step_id,
            attempt,
            error_code="UNKNOWN_OUTCOME",
            error_message=reason,
            committed_event=committed,
        )

    async def _mark_step_cancelled(
        self,
        ctx: InMemoryRunContext,
        step_id: str,
        attempt: StepAttempt | None = None,
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.mark_step_cancelled(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                attempt=attempt,
            )
        ctx.mark_step_cancelled(step_id, attempt, committed_event=committed)

    async def _check_cancellation(self, ctx: InMemoryRunContext) -> bool:
        if ctx.cancellation_requested:
            return True
        if self._persistence is not None and await self._persistence.is_cancellation_requested(
            ctx.run_id
        ):
            ctx.cancellation_requested = True
            return True
        return False

    async def _fail_step_without_attempt(
        self,
        ctx: InMemoryRunContext,
        step_id: str,
        *,
        error_code: str,
        error_message: str,
    ) -> None:
        sanitized_msg = redact_text(error_message, extra_secrets=self._extra_secrets)
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.mark_step_failed_without_attempt(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                error_code=error_code,
                error_message=sanitized_msg,
            )
        ctx.mark_step_failed_without_attempt(
            step_id,
            error_code=error_code,
            error_message=sanitized_msg,
            committed_event=committed,
        )

    async def _authorize_step_dispatch(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
    ) -> tuple[bool, int | None]:
        """Run the single authorization pipeline before dispatching ``step``.

        Returns ``(authorized_to_dispatch, max_result_bytes)``.
        When returning ``(False, None)``, the step has already been transitioned
        to ``FAILED`` or ``WAITING_APPROVAL`` with durable audit events recorded.
        """
        # Agent steps authorize every tool call individually inside AgentLoopRunner
        # against the same PolicyEvaluator, ApprovalService, and operation ledger.
        if step.type is StepType.AGENT:
            return True, self._policy.max_result_bytes
        step_exec = ctx.step_executions[step.id]
        handler_name, handler_version, side_effect = self._get_step_metadata(step)
        try:
            arguments = self._build_step_arguments(step, ctx)
            argument_hash = sha256_hex(arguments)
        except (HandlerExecutionError, TypeError, ValueError) as exc:
            await self._fail_step_without_attempt(
                ctx,
                step.id,
                error_code=exc.code if isinstance(exc, HandlerExecutionError) else "INVALID_ARGS",
                error_message=str(exc),
            )
            return False, None

        is_retry = step_exec.attempt_count > 0
        auth_req = AuthorizationRequest(
            workflow_name=ctx.workflow.name,
            step_id=step.id,
            step_type=step.type,
            handler_name=handler_name,
            handler_version=handler_version,
            side_effect=side_effect,
            arguments=arguments,
            argument_hash=argument_hash,
            workflow_allowed_tools=step.allowed_tools,
            is_retry=is_retry,
        )
        eval_result = self._evaluator.evaluate(auth_req)
        summary = build_redacted_summary(handler_name, arguments, extra_secrets=self._extra_secrets)
        effective_decision = eval_result.decision
        effective_reason = eval_result.reason
        if (
            effective_decision is PolicyDecision.ALLOW
            and step.approval is ApprovalRequirement.REQUIRED
        ):
            effective_decision = PolicyDecision.REQUIRE_APPROVAL
            effective_reason = f"Step '{step.id}' explicitly requires human approval."

        approval_id_for_audit: str | None = None
        if self._persistence is not None:
            await self._persistence.upsert_policy_version(
                policy_id=self._policy.policy_id,
                policy_version=eval_result.policy_version,
                policy_hash=eval_result.policy_hash,
                rules_json=canonical_json(self._policy.model_dump(mode="json")),
            )

        if effective_decision is PolicyDecision.DENY:
            if self._persistence is not None:
                _aud, audit_evt = await self._persistence.record_authorization_audit(
                    run_id=ctx.run_id,
                    correlation_id=ctx.correlation_id,
                    step_id=step.id,
                    step_run_id=step_exec.step_run_id,
                    logical_operation_id=step_exec.logical_operation_id,
                    handler_name=handler_name,
                    handler_version=handler_version,
                    argument_hash=argument_hash,
                    policy_id=eval_result.policy_id,
                    policy_version=eval_result.policy_version,
                    decision=effective_decision.value,
                    rule_id=eval_result.rule_id,
                    reason=effective_reason,
                    approval_id=None,
                    redacted_summary=summary,
                )
                ctx.record_committed_event(audit_evt)
            else:
                ctx.emit_event(
                    EventType.POLICY_EVALUATED,
                    step_id=step.id,
                    payload={
                        "handler_name": handler_name,
                        "decision": effective_decision.value,
                        "rule_id": eval_result.rule_id,
                        "reason": effective_reason,
                        "redacted_summary": summary,
                    },
                )
            await self._fail_step_without_attempt(
                ctx,
                step.id,
                error_code="POLICY_DENIED",
                error_message=effective_reason,
            )
            return False, None

        if effective_decision is PolicyDecision.REQUIRE_APPROVAL:
            if self._persistence is None:
                await self._fail_step_without_attempt(
                    ctx,
                    step.id,
                    error_code="APPROVAL_PERSISTENCE_REQUIRED",
                    error_message=(
                        f"Step '{step.id}' requires human approval, which requires "
                        "SQLite persistence."
                    ),
                )
                return False, None

            existing = await self._persistence.find_approval_for_operation(
                run_id=ctx.run_id,
                step_run_id=step_exec.step_run_id,
                logical_operation_id=step_exec.logical_operation_id,
                argument_hash=argument_hash,
                policy_version=eval_result.policy_version,
            )
            now = self._clock.now()
            if existing is not None:
                approval_id_for_audit = existing.request.approval_id
                status = existing.request.status
                if status is ApprovalStatus.APPROVED:
                    try:
                        verify_approval_binding(
                            existing.request,
                            run_id=ctx.run_id,
                            step_run_id=step_exec.step_run_id,
                            logical_operation_id=step_exec.logical_operation_id,
                            tool_name=handler_name,
                            tool_version=handler_version,
                            argument_hash=argument_hash,
                            policy_version=eval_result.policy_version,
                            now=now,
                        )
                    except ApprovalError as exc:
                        await self._fail_step_without_attempt(
                            ctx,
                            step.id,
                            error_code=exc.code,
                            error_message=exc.message,
                        )
                        return False, None
                    if is_retry and not eval_result.allow_retry_with_approval:
                        await self._fail_step_without_attempt(
                            ctx,
                            step.id,
                            error_code="APPROVAL_RETRY_NOT_ALLOWED",
                            error_message=(
                                "Approved operation failed and policy does not permit "
                                "retrying under the same approval."
                            ),
                        )
                        return False, None
                elif status is ApprovalStatus.REJECTED:
                    await self._fail_step_without_attempt(
                        ctx,
                        step.id,
                        error_code="APPROVAL_REJECTED",
                        error_message=existing.request.decision_note or "Approval was rejected.",
                    )
                    return False, None
                elif status is ApprovalStatus.EXPIRED or now >= existing.request.expires_at:
                    if status is ApprovalStatus.REQUESTED:
                        await self._persistence.expire_due_approvals(now=now)
                    await self._fail_step_without_attempt(
                        ctx,
                        step.id,
                        error_code="APPROVAL_EXPIRED",
                        error_message=(
                            f"Approval '{existing.request.approval_id}' expired before dispatch."
                        ),
                    )
                    return False, None
                else:
                    # Still REQUESTED and not expired: keep waiting without duplicating request.
                    ctx.mark_step_waiting_approval(
                        step.id,
                        approval_id=existing.request.approval_id,
                        reason=effective_reason,
                        committed_events=[],
                    )
                    return False, None
            else:
                expires_at = now + timedelta(seconds=eval_result.approval_ttl_seconds)
                _aud, audit_evt = await self._persistence.record_authorization_audit(
                    run_id=ctx.run_id,
                    correlation_id=ctx.correlation_id,
                    step_id=step.id,
                    step_run_id=step_exec.step_run_id,
                    logical_operation_id=step_exec.logical_operation_id,
                    handler_name=handler_name,
                    handler_version=handler_version,
                    argument_hash=argument_hash,
                    policy_id=eval_result.policy_id,
                    policy_version=eval_result.policy_version,
                    decision=effective_decision.value,
                    rule_id=eval_result.rule_id,
                    reason=effective_reason,
                    approval_id=None,
                    redacted_summary=summary,
                )
                ctx.record_committed_event(audit_evt)
                rec, emitted, _created = await self._persistence.create_or_get_approval_request(
                    run_id=ctx.run_id,
                    step_run_id=step_exec.step_run_id,
                    step_id=step.id,
                    logical_operation_id=step_exec.logical_operation_id,
                    tool_name=handler_name,
                    tool_version=handler_version,
                    argument_hash=argument_hash,
                    policy_id=eval_result.policy_id,
                    policy_version=eval_result.policy_version,
                    summary=summary,
                    reason=effective_reason,
                    expires_at=expires_at,
                    correlation_id=ctx.correlation_id,
                    requested_at=now,
                )
                ctx.mark_step_waiting_approval(
                    step.id,
                    approval_id=rec.request.approval_id,
                    reason=effective_reason,
                    committed_events=emitted,
                )
                return False, None

        # Record audit event for ALLOW (or approved REQUIRE_APPROVAL).
        if self._persistence is not None:
            _aud, audit_evt = await self._persistence.record_authorization_audit(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step.id,
                step_run_id=step_exec.step_run_id,
                logical_operation_id=step_exec.logical_operation_id,
                handler_name=handler_name,
                handler_version=handler_version,
                argument_hash=argument_hash,
                policy_id=eval_result.policy_id,
                policy_version=eval_result.policy_version,
                decision=PolicyDecision.ALLOW.value
                if approval_id_for_audit is not None
                else effective_decision.value,
                rule_id=eval_result.rule_id,
                reason=effective_reason,
                approval_id=approval_id_for_audit,
                redacted_summary=summary,
            )
            ctx.record_committed_event(audit_evt)
        else:
            ctx.emit_event(
                EventType.POLICY_EVALUATED,
                step_id=step.id,
                payload={
                    "handler_name": handler_name,
                    "decision": effective_decision.value,
                    "rule_id": eval_result.rule_id,
                    "reason": effective_reason,
                    "redacted_summary": summary,
                },
            )
        return True, eval_result.max_result_bytes

    async def execute(self, ctx: InMemoryRunContext, *, resuming: bool = False) -> ExecutionResult:
        """Execute all schedulable steps in ``ctx`` until completion or termination."""
        steps_by_id: dict[str, StepDefinition] = {step.id: step for step in ctx.workflow.steps}
        effective_concurrency = min(self._max_concurrency, ctx.workflow.runtime.max_concurrency)
        claimed: set[str] = {
            step.id
            for step in ctx.workflow.steps
            if ctx.get_step_status(step.id) not in {StepStatus.PENDING, StepStatus.READY}
        }
        in_flight: dict[
            asyncio.Task[dict[str, Any] | AgentWaitingApproval], tuple[str, StepAttempt]
        ] = {}

        if self._persistence is not None:
            persisted_deadlines = await self._persistence.get_step_deadlines(ctx.run_id)
            for sid, rec in persisted_deadlines.items():
                ctx.step_operation_deadlines[sid] = rec.operation_deadline_at

        if not resuming or ctx.run_status in {
            RunStatus.PENDING,
            RunStatus.WAITING_APPROVAL,
            RunStatus.WAITING_RETRY,
            RunStatus.WAITING_RECONCILIATION,
        }:
            await self._transition_run(
                ctx,
                RunStatus.RUNNING,
                event_type=EventType.RUN_STARTED,
                payload={"max_concurrency": effective_concurrency, "resumed": resuming},
            )

        try:
            while True:
                cancel_requested = await self._check_cancellation(ctx)

                # 1. Propagate skips/failures for blocked deps or unsatisfied conditions.
                unselected_causes = {"unselected_branch", "all_branches_unselected"}
                skipped_any = True
                while skipped_any:
                    skipped_any = False
                    for step in ctx.workflow.steps:
                        if ctx.get_step_status(step.id) is not StepStatus.PENDING:
                            continue
                        is_all_settled = step.join_policy is JoinPolicy.ALL_SETTLED
                        skip_decision: tuple[str, str] | None = None
                        fail_missing_output: str | None = None
                        for dep in step.depends_on:
                            dep_status = ctx.get_step_status(dep.step_id)
                            if dep_status is StepStatus.FAILED:
                                skip_decision = (
                                    f"Blocked by failed dependency '{dep.step_id}'.",
                                    "failed_dependency",
                                )
                                break
                            if dep_status is StepStatus.CANCELLED:
                                skip_decision = (
                                    f"Blocked by cancelled dependency '{dep.step_id}'.",
                                    "cancelled_dependency",
                                )
                                break
                            if dep_status is StepStatus.UNKNOWN_OUTCOME:
                                skip_decision = (
                                    f"Blocked by unknown_outcome dependency '{dep.step_id}'.",
                                    "unknown_outcome_dependency",
                                )
                                break
                            if dep_status is StepStatus.SKIPPED:
                                dep_cause = ctx.skipped_causes.get(
                                    dep.step_id, "dependency_blocked"
                                )
                                is_unselected = dep_cause in unselected_causes
                                if is_all_settled and is_unselected:
                                    continue
                                if is_unselected:
                                    skip_decision = (
                                        f"Upstream branch '{dep.step_id}' was not selected.",
                                        "unselected_branch",
                                    )
                                else:
                                    skip_decision = (
                                        f"Blocked by skipped dependency '{dep.step_id}'.",
                                        dep_cause,
                                    )
                                break
                            if dep_status is StepStatus.SUCCEEDED and dep.when is not None:
                                upstream_out = ctx.outputs.get(dep.step_id) or {}
                                if dep.when.output_key not in upstream_out:
                                    fail_missing_output = (
                                        f"Step '{step.id}' branch condition references output "
                                        f"'{dep.when.output_key}' from '{dep.step_id}', "
                                        "which was not produced at runtime."
                                    )
                                    break
                                if not dep.when.evaluate(upstream_out):
                                    skip_decision = (
                                        f"Branch condition on '{dep.step_id}."
                                        f"{dep.when.output_key}' "
                                        f"({dep.when.operator.value}) evaluated to false.",
                                        "unselected_branch",
                                    )
                                    break
                        if fail_missing_output is not None:
                            await self._mark_step_ready(ctx, step.id)
                            await self._fail_step_without_attempt(
                                ctx,
                                step.id,
                                error_code="MISSING_REQUIRED_OUTPUT",
                                error_message=fail_missing_output,
                            )
                            skipped_any = True
                            continue
                        if skip_decision is not None:
                            await self._mark_step_skipped(
                                ctx,
                                step.id,
                                reason=skip_decision[0],
                                skip_cause=skip_decision[1],
                            )
                            skipped_any = True
                            continue
                        if is_all_settled and step.depends_on:
                            dep_statuses = [
                                ctx.get_step_status(dep.step_id) for dep in step.depends_on
                            ]
                            if all(st is StepStatus.SKIPPED for st in dep_statuses):
                                await self._mark_step_skipped(
                                    ctx,
                                    step.id,
                                    reason=(
                                        f"All upstream dependencies for join step '{step.id}' "
                                        "were unselected."
                                    ),
                                    skip_cause="all_branches_unselected",
                                )
                                skipped_any = True

                # 2. Release due WAITING_RETRY steps whose scheduled time has elapsed.
                now = self._clock.now()
                waiting_retry_times: list[datetime] = []
                if not cancel_requested:
                    for step in ctx.workflow.steps:
                        if ctx.get_step_status(step.id) is not StepStatus.WAITING_RETRY:
                            continue
                        step_exec = ctx.step_executions[step.id]
                        next_at = step_exec.next_retry_at
                        if next_at is not None and next_at > now:
                            waiting_retry_times.append(next_at)
                            continue
                        # Check deadlines before releasing for retry.
                        op_deadline = ctx.step_operation_deadlines.get(step.id)
                        wf_deadline = ctx.run_context.deadline_at
                        if (op_deadline is not None and now >= op_deadline) or (
                            wf_deadline is not None and now >= wf_deadline
                        ):
                            deadline_code = (
                                "OPERATION_DEADLINE_EXCEEDED"
                                if (op_deadline is not None and now >= op_deadline)
                                else "WORKFLOW_DEADLINE_EXCEEDED"
                            )
                            last_att = next(
                                (a for a in reversed(ctx.attempts) if a.step_id == step.id),
                                None,
                            )
                            if last_att is not None:
                                committed = None
                                if self._persistence is not None:
                                    committed = await self._persistence.complete_step_failed(
                                        run_id=ctx.run_id,
                                        correlation_id=ctx.correlation_id,
                                        step_id=step.id,
                                        attempt=last_att,
                                        error_code=deadline_code,
                                        error_message="Deadline exceeded before retry attempt.",
                                    )
                                ctx.complete_step_attempt_failed(
                                    step.id,
                                    last_att,
                                    error_code=deadline_code,
                                    error_message="Deadline exceeded before retry attempt.",
                                    committed_event=committed,
                                )
                            continue
                        committed = None
                        if self._persistence is not None:
                            committed = await self._persistence.release_step_for_retry(
                                run_id=ctx.run_id,
                                correlation_id=ctx.correlation_id,
                                step_id=step.id,
                            )
                        ctx.release_step_retry_to_ready(step.id, committed_event=committed)
                        claimed.discard(step.id)

                # 3. Promote PENDING steps whose dependency join contract is satisfied to READY.
                if not cancel_requested:
                    for step in ctx.workflow.steps:
                        if ctx.get_step_status(step.id) is not StepStatus.PENDING:
                            continue
                        if step.join_policy is JoinPolicy.ALL_SETTLED:
                            dep_statuses = [
                                ctx.get_step_status(dep.step_id) for dep in step.depends_on
                            ]
                            all_settled = all(
                                st is StepStatus.SUCCEEDED
                                or (
                                    st is StepStatus.SKIPPED
                                    and ctx.skipped_causes.get(dep.step_id) in unselected_causes
                                )
                                for st, dep in zip(dep_statuses, step.depends_on, strict=True)
                            )
                            has_succeeded = any(st is StepStatus.SUCCEEDED for st in dep_statuses)
                            if all_settled and has_succeeded:
                                await self._mark_step_ready(ctx, step.id)
                        elif all(
                            ctx.get_step_status(dep.step_id) is StepStatus.SUCCEEDED
                            for dep in step.depends_on
                        ):
                            await self._mark_step_ready(ctx, step.id)

                # 4. Launch READY steps up to effective_concurrency (bounded task creation).
                if not cancel_requested:
                    for step in ctx.workflow.steps:
                        if len(in_flight) >= effective_concurrency:
                            break
                        if (
                            ctx.get_step_status(step.id) is StepStatus.READY
                            and step.id not in claimed
                        ):
                            claimed.add(step.id)
                            authorized, max_res_bytes = await self._authorize_step_dispatch(
                                step, ctx
                            )
                            if not authorized:
                                continue
                            await self._ensure_step_deadlines(step, ctx)
                            now_dispatch = self._clock.now()
                            eff_timeout = self._compute_effective_timeout(
                                step, ctx, now=now_dispatch
                            )
                            attempt = await self._start_step_attempt(ctx, step.id)
                            task: asyncio.Task[dict[str, Any] | AgentWaitingApproval] = (
                                asyncio.create_task(
                                    self._run_step_with_slot(
                                        step,
                                        ctx,
                                        attempt,
                                        effective_timeout=eff_timeout,
                                        max_result_bytes=max_res_bytes,
                                    ),
                                    name=f"agentruntime:{ctx.run_id}:{step.id}",
                                )
                            )
                            in_flight[task] = (step.id, attempt)

                # 5. If cancellation was requested and nothing is in flight, cancel remaining.
                if cancel_requested and not in_flight:
                    await self._transition_run(
                        ctx,
                        RunStatus.CANCELLING,
                        event_type=EventType.RUN_CANCELLING,
                        payload={"in_flight_steps": []},
                    )
                    for step in ctx.workflow.steps:
                        if ctx.get_step_status(step.id) in {
                            StepStatus.PENDING,
                            StepStatus.READY,
                            StepStatus.WAITING_RETRY,
                            StepStatus.WAITING_APPROVAL,
                        }:
                            await self._mark_step_cancelled(ctx, step.id)
                    await self._transition_run(
                        ctx,
                        RunStatus.CANCELLED,
                        event_type=EventType.RUN_CANCELLED,
                    )
                    return ctx.build_result()

                # 6. Wait for active tasks or next scheduled retry time without busy-looping.
                if not in_flight:
                    if not waiting_retry_times:
                        break
                    next_due = min(waiting_retry_times)
                    sleep_s = max(0.0, (next_due - self._clock.now()).total_seconds())
                    await asyncio.sleep(sleep_s)
                    continue

                wait_timeout: float | None = None
                if waiting_retry_times:
                    next_due = min(waiting_retry_times)
                    wait_timeout = max(0.0, (next_due - self._clock.now()).total_seconds())

                done, _pending = await asyncio.wait(
                    in_flight.keys(),
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )

                for finished_task in done:
                    step_id, attempt = in_flight.pop(finished_task)
                    step_def = steps_by_id[step_id]
                    _hname, _hver, side_effect = self._get_step_metadata(step_def)
                    try:
                        output = finished_task.result()
                    except asyncio.CancelledError:
                        await self._mark_step_cancelled(ctx, step_id, attempt)
                    except BaseException as exc:
                        code_override = exc.code if isinstance(exc, HandlerExecutionError) else None
                        classified = classify_exception(
                            exc,
                            side_effect=side_effect,
                            attempt_id=attempt.attempt_id,
                            logical_operation_id=attempt.logical_operation_id,
                            code_override=code_override,
                        )
                        now_err = self._clock.now()
                        op_deadline = ctx.step_operation_deadlines.get(step_id)
                        wf_deadline = ctx.run_context.deadline_at
                        decision = evaluate_retry_policy(
                            classified=classified,
                            side_effect=side_effect,
                            policy=step_def.retry_policy,
                            attempt_number=attempt.attempt_number,
                            now=now_err,
                            rng=self._rng,
                            operation_deadline_at=op_deadline,
                            workflow_deadline_at=wf_deadline,
                        )
                        if (
                            decision.should_retry
                            and decision.backoff is not None
                            and not await self._check_cancellation(ctx)
                        ):
                            committed = None
                            if self._persistence is not None:
                                (
                                    _sched,
                                    retry_evt,
                                    committed,
                                ) = await self._persistence.schedule_step_retry(
                                    run_id=ctx.run_id,
                                    correlation_id=ctx.correlation_id,
                                    step_id=step_id,
                                    attempt=attempt,
                                    failure_category=classified.category.value,
                                    error_code=classified.code,
                                    error_message=classified.message,
                                    scheduled_retry_at=decision.backoff.scheduled_at,
                                    operation_deadline_at=op_deadline,
                                    jitter_ms=decision.backoff.jitter_seconds * 1000.0,
                                    retry_after_seconds=decision.backoff.retry_after_seconds,
                                    reason=decision.reason,
                                )
                                ctx.record_committed_event(retry_evt)
                            ctx.mark_step_waiting_retry(
                                step_id,
                                attempt,
                                next_retry_at=decision.backoff.scheduled_at,
                                error_code=classified.code,
                                error_message=classified.message,
                                committed_event=committed,
                            )
                        elif decision.outcome_unknown:
                            await self._mark_step_unknown_outcome(
                                ctx,
                                step_id,
                                attempt,
                                classification=side_effect.value,
                                reason=decision.reason,
                            )
                        else:
                            fail_code = classified.code
                            if decision.deadline_exceeded:
                                fail_code = (
                                    ErrorCategory.OPERATION_DEADLINE_EXCEEDED.value.upper()
                                    if op_deadline is not None
                                    else ErrorCategory.WORKFLOW_DEADLINE_EXCEEDED.value.upper()
                                )
                            await self._complete_step_failed(
                                ctx,
                                step_id,
                                attempt,
                                error_code=fail_code,
                                error_message=redact_text(
                                    classified.message, extra_secrets=self._extra_secrets
                                ),
                            )
                    else:
                        if isinstance(output, AgentWaitingApproval):
                            # Persistence transition to WAITING_APPROVAL + APPROVAL_REQUESTED
                            # was already committed atomically by create_or_get_approval_request.
                            ctx.mark_step_waiting_approval(
                                step_id,
                                approval_id=output.approval_id,
                                reason=output.reason,
                            )
                        else:
                            await self._complete_step_succeeded(ctx, step_id, attempt, output)

            # Determine terminal run outcome.
            statuses = {step.id: ctx.get_step_status(step.id) for step in ctx.workflow.steps}
            if all(
                status in {StepStatus.SUCCEEDED, StepStatus.SKIPPED} for status in statuses.values()
            ) and not any(status is StepStatus.FAILED for status in statuses.values()):
                await self._transition_run(
                    ctx,
                    RunStatus.SUCCEEDED,
                    event_type=EventType.RUN_COMPLETED,
                    payload={"step_count": len(steps_by_id)},
                )
            elif any(status is StepStatus.WAITING_APPROVAL for status in statuses.values()):
                waiting_steps = [
                    sid for sid, st in statuses.items() if st is StepStatus.WAITING_APPROVAL
                ]
                await self._transition_run(
                    ctx,
                    RunStatus.WAITING_APPROVAL,
                    event_type=EventType.RUN_WAITING_APPROVAL,
                    payload={"waiting_approval_steps": waiting_steps},
                )
            elif any(status is StepStatus.UNKNOWN_OUTCOME for status in statuses.values()):
                unknown_steps = [
                    sid for sid, st in statuses.items() if st is StepStatus.UNKNOWN_OUTCOME
                ]
                await self._transition_run(
                    ctx,
                    RunStatus.WAITING_RECONCILIATION,
                    event_type=EventType.RUN_WAITING_RECONCILIATION,
                    payload={"unknown_steps": unknown_steps},
                )
            else:
                failed_steps = [
                    sid for sid, st in statuses.items() if st is not StepStatus.SUCCEEDED
                ]
                if not ctx.errors:
                    ctx.errors.append(
                        StepErrorRecord(
                            code="WORKFLOW_INCOMPLETE",
                            message=f"Workflow terminated with non-succeeded steps: {failed_steps}",
                        )
                    )
                primary_error = ctx.errors[0]
                await self._transition_run(
                    ctx,
                    RunStatus.FAILED,
                    event_type=EventType.RUN_FAILED,
                    payload={"incomplete_steps": failed_steps},
                    error_code=primary_error.code,
                    error_message=primary_error.message,
                )

        except asyncio.CancelledError:
            await self._transition_run(
                ctx,
                RunStatus.CANCELLING,
                event_type=EventType.RUN_CANCELLING,
                payload={"in_flight_steps": sorted(sid for sid, _ in in_flight.values())},
            )
            active_tasks = list(in_flight.keys())
            for task in active_tasks:
                task.cancel()
            if active_tasks:
                await asyncio.gather(*active_tasks, return_exceptions=True)
            for task, (step_id, attempt) in list(in_flight.items()):
                in_flight.pop(task, None)
                if task.cancelled():
                    await self._mark_step_cancelled(ctx, step_id, attempt)
                else:
                    task_exc = task.exception()
                    if task_exc is None:
                        res = task.result()
                        if isinstance(res, AgentWaitingApproval):
                            ctx.mark_step_waiting_approval(
                                step_id,
                                approval_id=res.approval_id,
                                reason=res.reason,
                            )
                        else:
                            await self._complete_step_succeeded(ctx, step_id, attempt, res)
                    elif isinstance(task_exc, HandlerExecutionError):
                        await self._complete_step_failed(
                            ctx,
                            step_id,
                            attempt,
                            error_code=task_exc.code,
                            error_message=task_exc.message,
                        )
                    else:
                        await self._complete_step_failed(
                            ctx,
                            step_id,
                            attempt,
                            error_code="UNEXPECTED_HANDLER_ERROR",
                            error_message=f"{type(task_exc).__name__}: {task_exc}",
                        )
            for step in ctx.workflow.steps:
                if ctx.get_step_status(step.id) in {
                    StepStatus.PENDING,
                    StepStatus.READY,
                    StepStatus.WAITING_RETRY,
                }:
                    await self._mark_step_cancelled(ctx, step.id)
            await self._transition_run(
                ctx,
                RunStatus.CANCELLED,
                event_type=EventType.RUN_CANCELLED,
            )
            raise

        return ctx.build_result()
