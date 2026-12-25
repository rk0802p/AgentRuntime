"""Durable, bounded model-driven agent execution loop.

The model proposes actions (text, structured output, or tool calls). The runtime
owns execution state, tool authorization, approval gates, budget accounting,
persistence, recovery, and termination.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from agentruntime.core.context import InMemoryRunContext
from agentruntime.core.schema_validation import (
    SchemaValidationError,
    compile_json_schema,
    validate_json_value,
)
from agentruntime.exceptions import ApprovalError, BudgetError, PolicyError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.common import canonical_json, deep_thaw, sha256_hex
from agentruntime.models.events import EventType
from agentruntime.models.execution import StepAttempt
from agentruntime.models.model import (
    MessageRole,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    ToolCallRequest,
    ToolSchemaRef,
)
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType
from agentruntime.persistence.agent_repository import (
    AgentRepository,
    AgentToolRequestRecord,
    ModelCallRecord,
)
from agentruntime.providers.base import ProviderError
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.reliability.budgets import AgentBudgetLimits, compute_tool_call_signature
from agentruntime.reliability.retry import Clock, SystemClock
from agentruntime.security.approvals import verify_approval_binding
from agentruntime.security.evaluator import AuthorizationRequest, PolicyEvaluator
from agentruntime.security.permissions import (
    build_redacted_summary,
    serialized_json_bytes,
    validate_result_size,
)
from agentruntime.security.policies import PolicyDecision, SecurityPolicy, default_deny_policy
from agentruntime.security.redaction import redact_text
from agentruntime.tools.registry import (
    HandlerExecutionError,
    RegisteredTool,
    ToolRegistry,
    invoke_registered_handler,
)

if TYPE_CHECKING:
    from agentruntime.persistence.repositories import SQLitePersistence


@dataclass(frozen=True, slots=True)
class AgentWaitingApproval:
    """Returned when an agent tool call pauses awaiting persistent human approval."""

    approval_id: str
    tool_name: str
    reason: str
    logical_operation_id: str
    argument_hash: str
    policy_version: str


def _validate_structured_output(
    value: dict[str, Any],
    schema: Mapping[str, Any],
) -> list[str]:
    """Validate a dict output using bounded, offline-safe JSON Schema validation."""
    return validate_json_value(value, schema)


def _build_tool_schema_refs(
    step: StepDefinition,
    tool_registry: ToolRegistry,
) -> tuple[ToolSchemaRef, ...]:
    """Expose only allowed, registered tool schemas (never side-effect authority)."""
    if step.allowed_tools:
        registered = tool_registry.names()
        names = [name for name in step.allowed_tools if name in registered]
    else:
        names = sorted(tool_registry.names())

    refs: list[ToolSchemaRef] = []
    for name in names:
        entry: RegisteredTool = tool_registry.get(name)
        schema: dict[str, Any] = (
            entry.input_model.model_json_schema()
            if entry.input_model is not None
            else {"type": "object"}
        )
        refs.append(
            ToolSchemaRef(
                name=entry.name,
                description=entry.description,
                input_schema=schema,
            )
        )
    return tuple(refs)


def _derive_tool_operation_id(
    session_id: str,
    iteration: int,
    request_order: int,
) -> str:
    """Stable runtime-generated logical operation ID (independent of provider call_id)."""
    return f"{session_id}:i{iteration}:t{request_order}"


def _derive_model_operation_id(session_id: str, iteration: int) -> str:
    return f"{session_id}:i{iteration}:model"


class AgentLoopRunner:
    """Executes one ``StepType.AGENT`` node with durable state, budgets, and policies."""

    def __init__(
        self,
        *,
        provider_registry: ProviderRegistry,
        tool_registry: ToolRegistry,
        security_policy: SecurityPolicy | None = None,
        persistence: SQLitePersistence | None = None,
        clock: Clock | None = None,
        extra_secrets: Sequence[str] = (),
        fault_hook: Callable[[str], None] | None = None,
        observability: Any | None = None,
        parallel_tool_calls: bool = True,
        max_parallel_tool_calls: int = 4,
        global_tool_semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        if max_parallel_tool_calls < 1:
            raise ValueError("max_parallel_tool_calls must be >= 1.")
        self._providers = provider_registry
        self._tools = tool_registry
        self._observability = observability
        self._parallel_tool_calls = parallel_tool_calls
        self._max_parallel_tool_calls = max_parallel_tool_calls
        self._global_tool_semaphore = global_tool_semaphore
        self._policy = security_policy if security_policy is not None else default_deny_policy()
        self._evaluator = PolicyEvaluator(self._policy)
        self._persistence = persistence
        self._agent_repo: AgentRepository | None = (
            AgentRepository(persistence.db, persistence.events) if persistence is not None else None
        )
        self._clock: Clock = clock if clock is not None else SystemClock()
        self._extra_secrets: tuple[str, ...] = tuple(extra_secrets)
        self._fault_hook = fault_hook

    def _fire_hook(self, boundary: str) -> None:
        if self._fault_hook is not None:
            self._fault_hook(boundary)

    def _can_parallelize_batch(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        tool_calls: Sequence[ToolCallRequest],
    ) -> bool:
        """Return True only when every tool call in the batch is explicitly safe and independent.

        Requires trusted registry metadata (never inferred from tool names or model output):
        - ``side_effect`` in ``{PURE, READ_ONLY}`` AND ``parallel_safe=True``.
        - ``PolicyDecision.ALLOW`` for every tool call.
        - Duplicate calls to the same tool require ``thread_safe=True``.
        - No overlapping ``resource_keys`` or shared ``concurrency_group``.
        """
        if not self._parallel_tool_calls or len(tool_calls) < 2:
            return False
        seen_tools: set[str] = set()
        seen_resources: set[str] = set()
        seen_groups: set[str] = set()
        for tc in tool_calls:
            try:
                entry = self._tools.get(tc.tool_name)
                arg_hash = sha256_hex(tc.arguments)
            except Exception:
                return False
            if entry.side_effect not in {SideEffectCategory.PURE, SideEffectCategory.READ_ONLY}:
                return False
            if not entry.parallel_safe:
                return False
            if entry.name in seen_tools and not entry.thread_safe:
                return False
            if any(rk in seen_resources for rk in entry.resource_keys):
                return False
            if entry.concurrency_group is not None and entry.concurrency_group in seen_groups:
                return False
            eval_res = self._evaluator.evaluate(
                AuthorizationRequest(
                    workflow_name=ctx.workflow.name,
                    step_id=step.id,
                    step_type=StepType.TOOL,
                    handler_name=entry.name,
                    handler_version=entry.version,
                    side_effect=entry.side_effect,
                    arguments=tc.arguments,
                    argument_hash=arg_hash,
                    workflow_allowed_tools=step.allowed_tools,
                )
            )
            if eval_res.decision is not PolicyDecision.ALLOW:
                return False
            seen_tools.add(entry.name)
            seen_resources.update(entry.resource_keys)
            if entry.concurrency_group is not None:
                seen_groups.add(entry.concurrency_group)
        return True

    def _preflight_batch_repeats(
        self,
        tool_calls: Sequence[ToolCallRequest],
        *,
        last_tool_sig: str | None,
        repeated_count: int,
        max_repeated: int,
    ) -> list[tuple[str, int]] | None:
        """Compute repeat counters; return ``None`` if any call would hit repeat limit."""
        sig = last_tool_sig
        count = repeated_count
        out: list[tuple[str, int]] = []
        for tc in tool_calls:
            cur_sig = compute_tool_call_signature(tc.tool_name, tc.arguments)
            if cur_sig == sig:
                count += 1
            else:
                sig = cur_sig
                count = 1
            if count > max_repeated:
                return None
            out.append((cur_sig, count))
        return out

    def _resolve_budget_limits(
        self,
        ctx: InMemoryRunContext,
        arguments: Mapping[str, Any],
    ) -> AgentBudgetLimits:
        wf_budget = ctx.workflow.budget
        max_model = wf_budget.max_model_calls
        max_tool = wf_budget.max_tool_calls
        max_iter = wf_budget.max_agent_iterations
        max_tokens = wf_budget.max_total_tokens

        # Step-level overrides may only RESTRICT, never exceed workflow budget.
        raw_iter = arguments.get("max_iterations")
        if isinstance(raw_iter, int) and not isinstance(raw_iter, bool) and raw_iter >= 0:
            max_iter = min(max_iter, raw_iter)
        raw_model = arguments.get("max_model_calls")
        if isinstance(raw_model, int) and not isinstance(raw_model, bool) and raw_model >= 0:
            max_model = min(max_model, raw_model)
        raw_tool = arguments.get("max_tool_calls")
        if isinstance(raw_tool, int) and not isinstance(raw_tool, bool) and raw_tool >= 0:
            max_tool = min(max_tool, raw_tool)

        max_invalid = arguments.get("max_consecutive_invalid_responses", 2)
        if not isinstance(max_invalid, int) or isinstance(max_invalid, bool) or max_invalid < 1:
            max_invalid = 2
        max_repeated = arguments.get("max_repeated_tool_calls", 3)
        if not isinstance(max_repeated, int) or isinstance(max_repeated, bool) or max_repeated < 1:
            max_repeated = 3

        return AgentBudgetLimits(
            max_model_calls=max_model,
            max_tool_calls=max_tool,
            max_agent_iterations=max_iter,
            max_total_tokens=max_tokens,
            max_consecutive_invalid_responses=max_invalid,
            max_repeated_tool_calls=max_repeated,
            max_context_bytes=self._policy.max_argument_bytes,
            max_response_bytes=min(self._policy.max_result_bytes, wf_budget.max_tool_output_bytes),
        )

    def _build_initial_messages(self, arguments: Mapping[str, Any]) -> list[ModelMessage]:
        messages: list[ModelMessage] = []
        system_prompt = arguments.get("system_prompt")
        if isinstance(system_prompt, str) and system_prompt.strip():
            messages.append(ModelMessage(role=MessageRole.SYSTEM, content=system_prompt))
        task = arguments.get("task") or arguments.get("prompt") or ""
        if not isinstance(task, str):
            task = canonical_json(task)
        messages.append(ModelMessage(role=MessageRole.USER, content=task))
        return messages

    def _check_deadline(
        self,
        *,
        now: datetime,
        wf_deadline: datetime | None,
        op_deadline: datetime | None,
        session_deadline: datetime | None,
    ) -> None:
        for label, dl in (
            ("workflow", wf_deadline),
            ("operation", op_deadline),
            ("agent session", session_deadline),
        ):
            if dl is not None and now >= dl:
                raise HandlerExecutionError(
                    f"Agent execution stopped: {label} deadline exceeded at {dl.isoformat()}.",
                    code="DEADLINE_EXCEEDED",
                    details={"deadline_scope": label, "deadline_at": dl.isoformat()},
                )

    def _remaining_timeout(
        self,
        *,
        now: datetime,
        effective_timeout: float | None,
        wf_deadline: datetime | None,
        op_deadline: datetime | None,
        session_deadline: datetime | None,
    ) -> float | None:
        candidates: list[float] = []
        if effective_timeout is not None:
            candidates.append(effective_timeout)
        for dl in (wf_deadline, op_deadline, session_deadline):
            if dl is not None:
                candidates.append((dl - now).total_seconds())
        return min(candidates) if candidates else None

    async def execute(
        self,
        *,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        attempt: StepAttempt,
        arguments: dict[str, Any],
        effective_timeout: float | None,
    ) -> dict[str, Any] | AgentWaitingApproval:
        """Run or resume an agent step until completion, approval wait, or terminal error."""
        assert step.provider is not None
        registered_provider = self._providers.get(step.provider)
        model_name = str(arguments.get("model") or registered_provider.default_model)
        output_schema_raw = arguments.get("output_schema")
        output_schema: Mapping[str, Any] | None = (
            output_schema_raw if isinstance(output_schema_raw, Mapping) else None
        )
        if output_schema is not None:
            try:
                compile_json_schema(output_schema)
            except SchemaValidationError as exc:
                raise HandlerExecutionError(
                    exc.message,
                    code=exc.code,
                    details=exc.details,
                ) from exc
        limits = self._resolve_budget_limits(ctx, arguments)
        tool_schemas = _build_tool_schema_refs(step, self._tools)
        initial_messages = self._build_initial_messages(arguments)

        if self._persistence is not None and self._agent_repo is not None:
            return await self._execute_persistent(
                step=step,
                ctx=ctx,
                attempt=attempt,
                registered_provider_name=registered_provider.name,
                registered_provider_version=registered_provider.version,
                provider=registered_provider.provider,
                model_name=model_name,
                output_schema=output_schema,
                limits=limits,
                tool_schemas=tool_schemas,
                initial_messages=initial_messages,
                effective_timeout=effective_timeout,
            )
        return await self._execute_in_memory(
            step=step,
            ctx=ctx,
            attempt=attempt,
            provider_name=registered_provider.name,
            provider=registered_provider.provider,
            model_name=model_name,
            output_schema=output_schema,
            limits=limits,
            tool_schemas=tool_schemas,
            initial_messages=initial_messages,
            effective_timeout=effective_timeout,
        )

    async def _authorize_and_run_tool(
        self,
        *,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        tool_call: ToolCallRequest,
        logical_operation_id: str,
        step_run_id: str,
        max_result_bytes: int,
        effective_timeout: float | None,
        now: datetime,
    ) -> tuple[str, dict[str, Any] | None, str | None, str | None, AgentWaitingApproval | None]:
        """Run the Stage 6 authorization pipeline and dispatch a single tool call.

        Returns ``(status, result, error_code, error_message, waiting_approval)``.
        """
        if tool_call.tool_name not in self._tools.names():
            return (
                "failed",
                None,
                "UNKNOWN_TOOL",
                f"Tool '{tool_call.tool_name}' is not registered.",
                None,
            )

        tool_entry = self._tools.get(tool_call.tool_name)
        args = deep_thaw(tool_call.arguments)
        arg_hash = sha256_hex(args)
        auth_req = AuthorizationRequest(
            workflow_name=ctx.workflow.name,
            step_id=step.id,
            step_type=StepType.TOOL,
            handler_name=tool_entry.name,
            handler_version=tool_entry.version,
            side_effect=tool_entry.side_effect,
            arguments=args,
            argument_hash=arg_hash,
            workflow_allowed_tools=step.allowed_tools,
            is_retry=False,
        )
        obs = self._observability
        if obs is not None and obs.config.enabled:
            with obs.tracer.span(
                "agentruntime.tool.authorize",
                attributes={
                    "agentruntime.run_id": ctx.run_id,
                    "agentruntime.step_id": step.id,
                    "agentruntime.logical_operation_id": logical_operation_id,
                    "agentruntime.tool_name": tool_entry.name,
                    "agentruntime.side_effect": tool_entry.side_effect.value,
                },
            ) as auth_span:
                evaluation = self._evaluator.evaluate(auth_req)
                auth_span.set_attribute("agentruntime.policy_decision", evaluation.decision.value)
                obs.metrics.increment(
                    "auth_decisions",
                    attributes={"decision": evaluation.decision.value},
                )
        else:
            evaluation = self._evaluator.evaluate(auth_req)
        approval_id: str | None = None

        if evaluation.decision is PolicyDecision.DENY:
            if self._persistence is not None:
                await self._persistence.record_authorization_audit(
                    run_id=ctx.run_id,
                    correlation_id=ctx.run_context.correlation_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    step_id=step.id,
                    handler_name=tool_entry.name,
                    handler_version=tool_entry.version,
                    argument_hash=arg_hash,
                    policy_id=evaluation.policy_id,
                    policy_version=evaluation.policy_version,
                    decision=evaluation.decision.value,
                    rule_id=evaluation.rule_id,
                    reason=evaluation.reason,
                    approval_id=None,
                    redacted_summary=build_redacted_summary(
                        tool_entry.name, args, extra_secrets=self._extra_secrets
                    ),
                )
            return (
                "denied",
                None,
                "POLICY_DENIED",
                redact_text(evaluation.reason, extra_secrets=self._extra_secrets),
                None,
            )

        if evaluation.decision is PolicyDecision.REQUIRE_APPROVAL:
            if self._persistence is None:
                return (
                    "denied",
                    None,
                    "APPROVAL_REQUIRED",
                    "Approval gate requires persistent SQLite storage.",
                    None,
                )
            existing = await self._persistence.find_approval_for_operation(
                run_id=ctx.run_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                argument_hash=arg_hash,
                policy_version=evaluation.policy_version,
            )
            if existing is None:
                expires_at = now + timedelta(seconds=evaluation.approval_ttl_seconds)
                summary = build_redacted_summary(
                    tool_entry.name, args, extra_secrets=self._extra_secrets
                )
                (
                    existing,
                    _emitted,
                    _created,
                ) = await self._persistence.create_or_get_approval_request(
                    run_id=ctx.run_id,
                    step_run_id=step_run_id,
                    step_id=step.id,
                    correlation_id=ctx.run_context.correlation_id,
                    logical_operation_id=logical_operation_id,
                    tool_name=tool_entry.name,
                    tool_version=tool_entry.version,
                    argument_hash=arg_hash,
                    policy_id=evaluation.policy_id,
                    policy_version=evaluation.policy_version,
                    summary=summary,
                    reason=evaluation.reason,
                    requested_at=now,
                    expires_at=expires_at,
                )
            approval_id = existing.request.approval_id
            if existing.request.status is ApprovalStatus.REQUESTED:
                if now >= existing.request.expires_at:
                    return (
                        "denied",
                        None,
                        "APPROVAL_EXPIRED",
                        f"Approval '{approval_id}' expired.",
                        None,
                    )
                return (
                    "waiting_approval",
                    None,
                    None,
                    None,
                    AgentWaitingApproval(
                        approval_id=approval_id,
                        tool_name=tool_entry.name,
                        reason=evaluation.reason,
                        logical_operation_id=logical_operation_id,
                        argument_hash=arg_hash,
                        policy_version=evaluation.policy_version,
                    ),
                )
            try:
                verify_approval_binding(
                    existing.request,
                    run_id=ctx.run_id,
                    step_run_id=step_run_id,
                    logical_operation_id=logical_operation_id,
                    tool_name=tool_entry.name,
                    tool_version=tool_entry.version,
                    argument_hash=arg_hash,
                    policy_version=evaluation.policy_version,
                    now=now,
                )
            except ApprovalError as exc:
                return (
                    "denied",
                    None,
                    exc.code,
                    redact_text(exc.message, extra_secrets=self._extra_secrets),
                    None,
                )
        elif self._persistence is not None:
            await self._persistence.record_authorization_audit(
                run_id=ctx.run_id,
                correlation_id=ctx.run_context.correlation_id,
                step_run_id=step_run_id,
                logical_operation_id=logical_operation_id,
                step_id=step.id,
                handler_name=tool_entry.name,
                handler_version=tool_entry.version,
                argument_hash=arg_hash,
                policy_id=evaluation.policy_id,
                policy_version=evaluation.policy_version,
                decision=evaluation.decision.value,
                rule_id=evaluation.rule_id,
                reason=evaluation.reason,
                approval_id=None,
                redacted_summary=build_redacted_summary(
                    tool_entry.name, args, extra_secrets=self._extra_secrets
                ),
            )

        # Record operation dispatch in the shared Stage 5 operation ledger.
        if self._persistence is not None:
            existing_op = await self._persistence.get_operation_ledger(logical_operation_id)
            if (
                existing_op is not None
                and existing_op.dispatch_state in {"dispatched", "outcome_unknown"}
                and tool_entry.side_effect is SideEffectCategory.NON_IDEMPOTENT
            ):
                if existing_op.dispatch_state == "dispatched":
                    await self._persistence.record_operation_outcome(
                        logical_operation_id=logical_operation_id,
                        dispatch_state="outcome_unknown",
                        outcome_evidence={"reason": "interrupted_non_idempotent_dispatch"},
                    )
                return (
                    "failed",
                    None,
                    "UNKNOWN_OUTCOME",
                    (
                        f"Operation '{logical_operation_id}' was already dispatched with "
                        "unknown outcome and cannot be safely repeated."
                    ),
                    None,
                )

            external_key = (
                logical_operation_id
                if tool_entry.side_effect
                in {SideEffectCategory.IDEMPOTENT, SideEffectCategory.RECONCILABLE}
                else None
            )
            if external_key is not None:
                param_name: str | None = tool_entry.idempotency_param_name
                if (
                    param_name is None
                    and tool_entry.input_model is not None
                    and "idempotency_key" in tool_entry.input_model.model_fields
                ):
                    param_name = "idempotency_key"
                if param_name is not None and param_name not in args:
                    args[param_name] = external_key
            request_fp = sha256_hex(
                {
                    "handler_name": tool_entry.name,
                    "handler_version": tool_entry.version,
                    "arguments": args,
                }
            )
            await self._persistence.record_operation_dispatch(
                logical_operation_id=logical_operation_id,
                run_id=ctx.run_id,
                step_run_id=step_run_id,
                step_id=step.id,
                handler_name=tool_entry.name,
                handler_version=tool_entry.version,
                request_fingerprint=request_fp,
                side_effect_category=tool_entry.side_effect.value,
                external_idempotency_key=external_key,
            )

        try:

            async def _dispatch_with_tool_slot() -> Any:
                coro = invoke_registered_handler(
                    name=tool_entry.name,
                    handler=tool_entry.handler,
                    is_async=tool_entry.is_async,
                    arguments=args,
                    input_model=tool_entry.input_model,
                    output_model=tool_entry.output_model,
                )
                if self._global_tool_semaphore is None:
                    return await coro
                async with self._global_tool_semaphore:
                    return await coro

            obs = self._observability
            if obs is not None and obs.config.enabled:
                obs.metrics.increment(
                    "tool_dispatches",
                    attributes={"side_effect": tool_entry.side_effect.value},
                )
                with obs.tracer.span(
                    "agentruntime.tool.dispatch",
                    attributes={
                        "agentruntime.run_id": ctx.run_id,
                        "agentruntime.step_id": step.id,
                        "agentruntime.logical_operation_id": logical_operation_id,
                        "agentruntime.tool_name": tool_entry.name,
                        "agentruntime.side_effect": tool_entry.side_effect.value,
                    },
                ):
                    if effective_timeout is not None:
                        raw_out = await asyncio.wait_for(
                            _dispatch_with_tool_slot(), timeout=max(0.001, effective_timeout)
                        )
                    else:
                        raw_out = await _dispatch_with_tool_slot()
            elif effective_timeout is not None:
                raw_out = await asyncio.wait_for(
                    _dispatch_with_tool_slot(), timeout=max(0.001, effective_timeout)
                )
            else:
                raw_out = await _dispatch_with_tool_slot()
            validate_result_size(raw_out, max_bytes=max_result_bytes)
        except TimeoutError:
            if self._persistence is not None:
                is_safe = tool_entry.side_effect in {
                    SideEffectCategory.PURE,
                    SideEffectCategory.READ_ONLY,
                }
                await self._persistence.record_operation_outcome(
                    logical_operation_id=logical_operation_id,
                    dispatch_state="failed" if is_safe else "outcome_unknown",
                    outcome_evidence={"error_code": "ATTEMPT_TIMEOUT"},
                )
            return (
                "failed",
                None,
                "ATTEMPT_TIMEOUT",
                f"Tool '{tool_entry.name}' timed out.",
                None,
            )
        except (HandlerExecutionError, PolicyError) as exc:
            if self._persistence is not None:
                pre_dispatch_codes = {
                    "INVALID_INPUT_SCHEMA",
                    "UNKNOWN_TOOL",
                    "POLICY_DENIED",
                    "SCHEMA_VALIDATION_ERROR",
                }
                is_safe = exc.code in pre_dispatch_codes or tool_entry.side_effect in {
                    SideEffectCategory.PURE,
                    SideEffectCategory.READ_ONLY,
                }
                await self._persistence.record_operation_outcome(
                    logical_operation_id=logical_operation_id,
                    dispatch_state="failed" if is_safe else "outcome_unknown",
                    outcome_evidence={"error_code": exc.code},
                )
            return (
                "failed",
                None,
                exc.code,
                redact_text(exc.message, extra_secrets=self._extra_secrets),
                None,
            )

        if self._persistence is not None:
            await self._persistence.record_operation_outcome(
                logical_operation_id=logical_operation_id,
                dispatch_state="succeeded",
                outcome_evidence={"output_hash": sha256_hex(raw_out)},
            )
        return ("succeeded", raw_out, None, None, None)

    async def _execute_persistent(
        self,
        *,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        attempt: StepAttempt,
        registered_provider_name: str,
        registered_provider_version: str,
        provider: Any,
        model_name: str,
        output_schema: Mapping[str, Any] | None,
        limits: AgentBudgetLimits,
        tool_schemas: tuple[ToolSchemaRef, ...],
        initial_messages: list[ModelMessage],
        effective_timeout: float | None,
    ) -> dict[str, Any] | AgentWaitingApproval:
        assert self._persistence is not None and self._agent_repo is not None
        step_exec = ctx.step_executions[step.id]
        wf_deadline = ctx.run_context.deadline_at
        op_deadline = ctx.step_operation_deadlines.get(step.id)

        await self._agent_repo.ensure_workflow_budget(
            run_id=ctx.run_id,
            max_model_calls=ctx.workflow.budget.max_model_calls,
            max_tool_calls=ctx.workflow.budget.max_tool_calls,
            max_agent_iterations=ctx.workflow.budget.max_agent_iterations,
            max_total_tokens=ctx.workflow.budget.max_total_tokens,
            now=self._clock.now(),
        )
        session, _created = await self._agent_repo.get_or_create_session(
            run_id=ctx.run_id,
            step_run_id=step_exec.step_run_id,
            step_id=step.id,
            correlation_id=ctx.run_context.correlation_id,
            provider_name=registered_provider_name,
            provider_version=registered_provider_version,
            model_name=model_name,
            deadline_at=(
                self._clock.now() + timedelta(seconds=limits.max_session_duration_seconds)
                if limits.max_session_duration_seconds is not None
                else None
            ),
            initial_messages=initial_messages,
            now=self._clock.now(),
        )

        last_tool_sig = session.last_tool_signature
        repeated_count = session.repeated_tool_count
        consecutive_invalid = session.consecutive_invalid_responses

        # Reconcile any model call interrupted in a previous process before looping.
        existing_calls = await self._agent_repo.list_model_calls(session.session_id)
        for call_rec in existing_calls:
            if call_rec.status == "dispatched":
                await self._agent_repo.fail_model_call(
                    model_call=call_rec,
                    step_id=step.id,
                    correlation_id=ctx.run_context.correlation_id,
                    status="interrupted",
                    error_code="PROCESS_INTERRUPTED",
                    error_message="Model call was in dispatched state during recovery.",
                    now=self._clock.now(),
                )

        # Resume from the earliest iteration that has a succeeded model call with unresolved
        # tool requests, or start at max(iteration) + 1.
        calls_by_iter: dict[int, list[ModelCallRecord]] = {}
        for call_rec in await self._agent_repo.list_model_calls(session.session_id):
            calls_by_iter.setdefault(call_rec.iteration, []).append(call_rec)

        iteration = 1
        while True:
            now = self._clock.now()
            self._check_deadline(
                now=now,
                wf_deadline=wf_deadline,
                op_deadline=op_deadline,
                session_deadline=session.deadline_at,
            )

            iter_calls = calls_by_iter.get(iteration, [])
            succeeded_call = next((c for c in iter_calls if c.status == "succeeded"), None)

            if succeeded_call is not None:
                response = succeeded_call.parsed_response()
                assert response is not None
                model_call_rec = succeeded_call
            else:
                if iteration > limits.max_agent_iterations:
                    await self._agent_repo.update_session_state(
                        session_id=session.session_id,
                        run_id=ctx.run_id,
                        step_id=step.id,
                        step_run_id=step_exec.step_run_id,
                        correlation_id=ctx.run_context.correlation_id,
                        status="budget_exceeded",
                        terminal_error={"code": "BUDGET_MAX_ITERATIONS"},
                        event_type=EventType.AGENT_STOPPED,
                        event_payload={
                            "session_id": session.session_id,
                            "reason": "BUDGET_MAX_ITERATIONS",
                            "iteration": iteration - 1,
                        },
                        now=now,
                    )
                    raise BudgetError(
                        f"Agent iteration limit ({limits.max_agent_iterations}) exceeded.",
                        code="BUDGET_MAX_ITERATIONS",
                    )

                msg_records = await self._agent_repo.list_messages(session.session_id)
                context_bytes = sum(m.payload_bytes for m in msg_records)
                if context_bytes > limits.max_context_bytes:
                    raise BudgetError(
                        f"Agent context size ({context_bytes} bytes) exceeds limit "
                        f"({limits.max_context_bytes} bytes).",
                        code="BUDGET_MAX_CONTEXT_BYTES",
                    )

                next_attempt = len(iter_calls) + 1
                model_op_id = _derive_model_operation_id(session.session_id, iteration)
                req_timeout = self._remaining_timeout(
                    now=now,
                    effective_timeout=effective_timeout,
                    wf_deadline=wf_deadline,
                    op_deadline=op_deadline,
                    session_deadline=session.deadline_at,
                )
                model_request = ModelRequest(
                    request_id=f"{model_op_id}-a{next_attempt}",
                    model=model_name,
                    messages=tuple(m.to_model_message() for m in msg_records),
                    tools=tool_schemas,
                    response_schema=dict(output_schema) if output_schema is not None else None,
                    timeout_seconds=min(req_timeout, 600.0) if req_timeout is not None else None,
                    provider_options={"iteration": iteration},
                )
                try:
                    model_call_rec = await self._agent_repo.reserve_and_create_model_call(
                        session_id=session.session_id,
                        run_id=ctx.run_id,
                        step_run_id=step_exec.step_run_id,
                        step_id=step.id,
                        correlation_id=ctx.run_context.correlation_id,
                        iteration=iteration,
                        attempt_number=next_attempt,
                        logical_operation_id=model_op_id,
                        provider_name=registered_provider_name,
                        model_name=model_name,
                        request=model_request,
                        now=now,
                    )
                except BudgetError:
                    raise

                calls_by_iter.setdefault(iteration, []).append(model_call_rec)
                self._fire_hook("after_model_dispatch")

                try:
                    obs = self._observability
                    if obs is not None and obs.config.enabled:
                        obs.metrics.increment(
                            "model_dispatches",
                            attributes={"provider": registered_provider_name},
                        )
                        with obs.tracer.span(
                            "agentruntime.model.request",
                            attributes={
                                "agentruntime.run_id": ctx.run_id,
                                "agentruntime.step_id": step.id,
                                "agentruntime.session_id": session.session_id,
                                "agentruntime.model_request_id": model_request.request_id,
                                "agentruntime.provider": registered_provider_name,
                                "agentruntime.model_name": model_name,
                                "agentruntime.iteration": iteration,
                            },
                        ):
                            if req_timeout is not None:
                                response = await asyncio.wait_for(
                                    provider.generate(model_request),
                                    timeout=max(0.001, req_timeout),
                                )
                            else:
                                response = await provider.generate(model_request)
                    elif req_timeout is not None:
                        response = await asyncio.wait_for(
                            provider.generate(model_request),
                            timeout=max(0.001, req_timeout),
                        )
                    else:
                        response = await provider.generate(model_request)
                except TimeoutError as exc:
                    await self._agent_repo.fail_model_call(
                        model_call=model_call_rec,
                        step_id=step.id,
                        correlation_id=ctx.run_context.correlation_id,
                        status="failed",
                        error_code="PROVIDER_TIMEOUT",
                        error_message="Model provider call timed out.",
                        now=self._clock.now(),
                    )
                    raise HandlerExecutionError(
                        "Model provider call timed out.",
                        code="PROVIDER_TIMEOUT",
                    ) from exc
                except ProviderError as exc:
                    safe_msg = redact_text(exc.message, extra_secrets=self._extra_secrets)
                    await self._agent_repo.fail_model_call(
                        model_call=model_call_rec,
                        step_id=step.id,
                        correlation_id=ctx.run_context.correlation_id,
                        status="failed",
                        error_code=exc.code,
                        error_message=safe_msg,
                        now=self._clock.now(),
                    )
                    raise HandlerExecutionError(
                        safe_msg,
                        code=exc.code,
                        details={"category": exc.category.value, "retryable": exc.retryable},
                    ) from exc

                # Validate response size before committing.
                resp_bytes = serialized_json_bytes(response.model_dump(mode="json"))
                if resp_bytes > limits.max_response_bytes:
                    await self._agent_repo.fail_model_call(
                        model_call=model_call_rec,
                        step_id=step.id,
                        correlation_id=ctx.run_context.correlation_id,
                        status="failed",
                        error_code="RESPONSE_SIZE_EXCEEDED",
                        error_message=(
                            f"Model response size ({resp_bytes} bytes) exceeds limit "
                            f"({limits.max_response_bytes} bytes)."
                        ),
                        increment_invalid=True,
                        now=self._clock.now(),
                    )
                    raise PolicyError(
                        f"Model response exceeds configured limit ({limits.max_response_bytes}).",
                        code="RESPONSE_SIZE_EXCEEDED",
                    )

                # Derive distinct runtime-owned logical operation IDs for each tool request.
                tool_op_specs: list[tuple[ToolCallRequest, str, str]] = []
                for order, tc in enumerate(response.tool_calls, start=1):
                    op_id = _derive_tool_operation_id(session.session_id, iteration, order)
                    arg_hash = sha256_hex(tc.arguments)
                    tool_op_specs.append((tc, op_id, arg_hash))

                await self._agent_repo.complete_model_call(
                    model_call=model_call_rec,
                    step_id=step.id,
                    correlation_id=ctx.run_context.correlation_id,
                    response=response,
                    tool_call_operation_ids=tool_op_specs,
                    now=self._clock.now(),
                )
                self._fire_hook("after_model_response")

            # Handle model response by stop reason.
            if response.stop_reason is ModelStopReason.TOOL_CALLS:
                tool_requests: list[
                    AgentToolRequestRecord
                ] = await self._agent_repo.list_tool_requests(model_call_rec.model_call_id)
                self._fire_hook("after_tool_request")
                pending_reqs = [
                    r
                    for r in tool_requests
                    if r.status not in {"succeeded", "failed", "denied", "cancelled"}
                ]
                pending_tcs = [
                    ToolCallRequest(
                        call_id=r.provider_call_id,
                        tool_name=r.tool_name,
                        arguments=r.arguments,
                    )
                    for r in pending_reqs
                ]
                budget_now = await self._agent_repo.get_workflow_budget(ctx.run_id)
                batch_fits_budget = budget_now is not None and (
                    budget_now.max_tool_calls - budget_now.tool_calls_reserved
                ) >= len(pending_reqs)
                preflight_repeats = (
                    self._preflight_batch_repeats(
                        pending_tcs,
                        last_tool_sig=last_tool_sig,
                        repeated_count=repeated_count,
                        max_repeated=limits.max_repeated_tool_calls,
                    )
                    if batch_fits_budget
                    else None
                )
                if preflight_repeats is not None and self._can_parallelize_batch(
                    step, ctx, pending_tcs
                ):
                    # 1. Reserve budgets strictly in request order (verified to fit whole batch).
                    sigs_and_counts = preflight_repeats
                    last_tool_sig, repeated_count = sigs_and_counts[-1]
                    for req_rec in pending_reqs:
                        await self._agent_repo.reserve_tool_call_budget(
                            session_id=session.session_id,
                            run_id=ctx.run_id,
                            step_run_id=step_exec.step_run_id,
                            step_id=step.id,
                            correlation_id=ctx.run_context.correlation_id,
                            logical_operation_id=req_rec.logical_operation_id,
                            now=self._clock.now(),
                        )
                    # 2. Dispatch eligible tools concurrently under batch + per-tool + global caps.
                    sem = asyncio.Semaphore(self._max_parallel_tool_calls)
                    per_tool_sems: dict[str, asyncio.Semaphore] = {}
                    for tc in pending_tcs:
                        tool_meta = self._tools.get(tc.tool_name)
                        if (
                            tool_meta.max_concurrency is not None
                            and tc.tool_name not in per_tool_sems
                        ):
                            per_tool_sems[tc.tool_name] = asyncio.Semaphore(
                                tool_meta.max_concurrency
                            )

                    async def _run_one(
                        req_rec: AgentToolRequestRecord,
                        tc: ToolCallRequest,
                        *,
                        _sem: asyncio.Semaphore = sem,
                        _tool_sems: Mapping[str, asyncio.Semaphore] = per_tool_sems,
                    ) -> tuple[
                        str,
                        dict[str, Any] | None,
                        str | None,
                        str | None,
                        AgentWaitingApproval | None,
                    ]:
                        async with _sem:
                            tool_sem = _tool_sems.get(tc.tool_name)
                            t_timeout = self._remaining_timeout(
                                now=self._clock.now(),
                                effective_timeout=effective_timeout,
                                wf_deadline=wf_deadline,
                                op_deadline=op_deadline,
                                session_deadline=session.deadline_at,
                            )
                            if tool_sem is None:
                                return await self._authorize_and_run_tool(
                                    step=step,
                                    ctx=ctx,
                                    tool_call=tc,
                                    logical_operation_id=req_rec.logical_operation_id,
                                    step_run_id=step_exec.step_run_id,
                                    max_result_bytes=limits.max_response_bytes,
                                    effective_timeout=t_timeout,
                                    now=self._clock.now(),
                                )
                            async with tool_sem:
                                return await self._authorize_and_run_tool(
                                    step=step,
                                    ctx=ctx,
                                    tool_call=tc,
                                    logical_operation_id=req_rec.logical_operation_id,
                                    step_run_id=step_exec.step_run_id,
                                    max_result_bytes=limits.max_response_bytes,
                                    effective_timeout=t_timeout,
                                    now=self._clock.now(),
                                )

                    raw_batch_results = await asyncio.gather(
                        *[
                            _run_one(req, tc)
                            for req, tc in zip(pending_reqs, pending_tcs, strict=True)
                        ],
                        return_exceptions=True,
                    )
                    # 3. Persist ALL completed sibling results in exact original request order
                    #    before returning any waiting_approval or re-raising any exception.
                    first_waiting: AgentWaitingApproval | None = None
                    first_exc: BaseException | None = None
                    for req_rec, (sig, rep_count), outcome in zip(
                        pending_reqs, sigs_and_counts, raw_batch_results, strict=True
                    ):
                        if isinstance(outcome, BaseException):
                            if first_exc is None:
                                first_exc = outcome
                            err_status = (
                                "cancelled"
                                if isinstance(outcome, asyncio.CancelledError)
                                else "failed"
                            )
                            err_code = (
                                "CANCELLED"
                                if isinstance(outcome, asyncio.CancelledError)
                                else type(outcome).__name__
                            )
                            await self._agent_repo.update_tool_request(
                                tool_request=req_rec,
                                status=err_status,
                                error_code=err_code,
                                error_message=redact_text(
                                    str(outcome), extra_secrets=self._extra_secrets
                                ),
                                append_tool_message=err_status != "cancelled",
                                tool_signature=sig,
                                repeated_tool_count=rep_count,
                                now=self._clock.now(),
                            )
                            continue
                        t_status, t_result, t_err_code, t_err_msg, waiting = outcome
                        if waiting is not None:
                            if first_waiting is None:
                                first_waiting = waiting
                            await self._agent_repo.update_tool_request(
                                tool_request=req_rec,
                                status="waiting_approval",
                                approval_id=waiting.approval_id,
                                tool_signature=sig,
                                repeated_tool_count=rep_count,
                                now=self._clock.now(),
                            )
                            continue
                        await self._agent_repo.update_tool_request(
                            tool_request=req_rec,
                            status=t_status,
                            result=t_result,
                            error_code=t_err_code,
                            error_message=t_err_msg,
                            append_tool_message=True,
                            tool_signature=sig,
                            repeated_tool_count=rep_count,
                            now=self._clock.now(),
                        )
                        self._fire_hook("after_tool_result")
                    if first_exc is not None:
                        raise first_exc
                    if first_waiting is not None:
                        await self._agent_repo.update_session_state(
                            session_id=session.session_id,
                            run_id=ctx.run_id,
                            step_id=step.id,
                            step_run_id=step_exec.step_run_id,
                            correlation_id=ctx.run_context.correlation_id,
                            status="waiting_approval",
                            now=self._clock.now(),
                        )
                        return first_waiting
                    iteration += 1
                    continue

                for req_rec in pending_reqs:
                    # Repeated tool-call loop protection.
                    sig = compute_tool_call_signature(req_rec.tool_name, req_rec.arguments)
                    if sig == last_tool_sig:
                        repeated_count += 1
                    else:
                        last_tool_sig = sig
                        repeated_count = 1
                    if repeated_count > limits.max_repeated_tool_calls:
                        await self._agent_repo.update_session_state(
                            session_id=session.session_id,
                            run_id=ctx.run_id,
                            step_id=step.id,
                            step_run_id=step_exec.step_run_id,
                            correlation_id=ctx.run_context.correlation_id,
                            status="budget_exceeded",
                            terminal_error={"code": "REPEATED_TOOL_CALL_LIMIT"},
                            event_type=EventType.AGENT_STOPPED,
                            event_payload={
                                "session_id": session.session_id,
                                "reason": "REPEATED_TOOL_CALL_LIMIT",
                                "tool_name": req_rec.tool_name,
                                "repeated_count": repeated_count,
                            },
                            now=self._clock.now(),
                        )
                        raise BudgetError(
                            f"Repeated tool-call limit ({limits.max_repeated_tool_calls}) "
                            f"exceeded for '{req_rec.tool_name}'.",
                            code="REPEATED_TOOL_CALL_LIMIT",
                        )

                    await self._agent_repo.reserve_tool_call_budget(
                        session_id=session.session_id,
                        run_id=ctx.run_id,
                        step_run_id=step_exec.step_run_id,
                        step_id=step.id,
                        correlation_id=ctx.run_context.correlation_id,
                        logical_operation_id=req_rec.logical_operation_id,
                        now=self._clock.now(),
                    )
                    tc = ToolCallRequest(
                        call_id=req_rec.provider_call_id,
                        tool_name=req_rec.tool_name,
                        arguments=req_rec.arguments,
                    )
                    t_timeout = self._remaining_timeout(
                        now=self._clock.now(),
                        effective_timeout=effective_timeout,
                        wf_deadline=wf_deadline,
                        op_deadline=op_deadline,
                        session_deadline=session.deadline_at,
                    )
                    (
                        t_status,
                        t_result,
                        t_err_code,
                        t_err_msg,
                        waiting,
                    ) = await self._authorize_and_run_tool(
                        step=step,
                        ctx=ctx,
                        tool_call=tc,
                        logical_operation_id=req_rec.logical_operation_id,
                        step_run_id=step_exec.step_run_id,
                        max_result_bytes=limits.max_response_bytes,
                        effective_timeout=t_timeout,
                        now=self._clock.now(),
                    )
                    if waiting is not None:
                        await self._agent_repo.update_tool_request(
                            tool_request=req_rec,
                            status="waiting_approval",
                            approval_id=waiting.approval_id,
                            tool_signature=sig,
                            repeated_tool_count=repeated_count,
                            now=self._clock.now(),
                        )
                        await self._agent_repo.update_session_state(
                            session_id=session.session_id,
                            run_id=ctx.run_id,
                            step_id=step.id,
                            step_run_id=step_exec.step_run_id,
                            correlation_id=ctx.run_context.correlation_id,
                            status="waiting_approval",
                            now=self._clock.now(),
                        )
                        return waiting

                    await self._agent_repo.update_tool_request(
                        tool_request=req_rec,
                        status=t_status,
                        result=t_result,
                        error_code=t_err_code,
                        error_message=t_err_msg,
                        append_tool_message=True,
                        tool_signature=sig,
                        repeated_tool_count=repeated_count,
                        now=self._clock.now(),
                    )
                    self._fire_hook("after_tool_result")

                iteration += 1
                continue

            if response.stop_reason is ModelStopReason.FINAL:
                if output_schema is not None:
                    candidate = response.structured_output
                    if candidate is None:
                        errors = ["Expected structured_output matching declared schema."]
                    else:
                        errors = _validate_structured_output(candidate, output_schema)
                    if errors:
                        consecutive_invalid += 1
                        await self._agent_repo.update_session_state(
                            session_id=session.session_id,
                            run_id=ctx.run_id,
                            step_id=step.id,
                            step_run_id=step_exec.step_run_id,
                            correlation_id=ctx.run_context.correlation_id,
                            status="running",
                            consecutive_invalid_responses=consecutive_invalid,
                            event_type=EventType.AGENT_OUTPUT_INVALID,
                            event_payload={
                                "session_id": session.session_id,
                                "iteration": iteration,
                                "errors": errors,
                                "consecutive_invalid": consecutive_invalid,
                            },
                            now=self._clock.now(),
                        )
                        if consecutive_invalid > limits.max_consecutive_invalid_responses:
                            raise HandlerExecutionError(
                                f"Agent exceeded invalid output limit "
                                f"({limits.max_consecutive_invalid_responses}): {errors}",
                                code="INVALID_AGENT_OUTPUT",
                                details={"errors": errors},
                            )
                        await self._agent_repo.append_message(
                            session_id=session.session_id,
                            message=ModelMessage(
                                role=MessageRole.USER,
                                content=(
                                    "Your previous output failed schema validation: "
                                    + "; ".join(errors)
                                    + ". Please return valid structured_output."
                                ),
                            ),
                            now=self._clock.now(),
                        )
                        iteration += 1
                        continue
                    assert candidate is not None
                    final_output = deep_thaw(candidate)
                else:
                    if response.structured_output is not None:
                        final_output = deep_thaw(response.structured_output)
                    else:
                        final_output = {"content": response.content or ""}

                self._fire_hook("before_agent_complete")
                await self._agent_repo.update_session_state(
                    session_id=session.session_id,
                    run_id=ctx.run_id,
                    step_id=step.id,
                    step_run_id=step_exec.step_run_id,
                    correlation_id=ctx.run_context.correlation_id,
                    status="succeeded",
                    final_output=final_output,
                    consecutive_invalid_responses=0,
                    event_type=EventType.AGENT_COMPLETED,
                    event_payload={
                        "session_id": session.session_id,
                        "iterations": iteration,
                    },
                    now=self._clock.now(),
                )
                return dict(final_output)

            # Unexpected stop reason (ERROR, MAX_TOKENS, STOP_SEQUENCE)
            err_code = response.error_code or f"MODEL_STOP_{response.stop_reason.value.upper()}"
            err_msg = response.error_message or (
                f"Agent stopped with non-final reason '{response.stop_reason.value}'."
            )
            raise HandlerExecutionError(err_msg, code=err_code)

    async def _execute_in_memory(
        self,
        *,
        step: StepDefinition,
        ctx: InMemoryRunContext,
        attempt: StepAttempt,
        provider_name: str,
        provider: Any,
        model_name: str,
        output_schema: Mapping[str, Any] | None,
        limits: AgentBudgetLimits,
        tool_schemas: tuple[ToolSchemaRef, ...],
        initial_messages: list[ModelMessage],
        effective_timeout: float | None,
    ) -> dict[str, Any]:
        """Lightweight in-memory agent loop (no persistence or human approval gates)."""
        session_id = f"mem_{uuid.uuid4().hex[:12]}"
        messages = list(initial_messages)
        model_calls = 0
        tool_calls = 0
        consecutive_invalid = 0
        last_tool_sig: str | None = None
        repeated_count = 0
        tokens_used = 0

        for iteration in range(1, limits.max_agent_iterations + 1):
            if model_calls >= limits.max_model_calls:
                raise BudgetError(
                    f"Model call limit ({limits.max_model_calls}) exceeded.",
                    code="BUDGET_MAX_MODEL_CALLS",
                )
            if limits.max_total_tokens is not None and tokens_used >= limits.max_total_tokens:
                raise BudgetError(
                    f"Token budget ({limits.max_total_tokens}) exceeded.",
                    code="BUDGET_MAX_TOKENS",
                )

            model_calls += 1
            model_request = ModelRequest(
                request_id=f"{session_id}-i{iteration}-m{model_calls}",
                model=model_name,
                messages=tuple(messages),
                tools=tool_schemas,
                response_schema=dict(output_schema) if output_schema is not None else None,
                timeout_seconds=(
                    min(effective_timeout, 600.0) if effective_timeout is not None else None
                ),
                provider_options={"iteration": iteration},
            )
            try:
                if effective_timeout is not None:
                    response: ModelResponse = await asyncio.wait_for(
                        provider.generate(model_request),
                        timeout=max(0.001, effective_timeout),
                    )
                else:
                    response = await provider.generate(model_request)
            except TimeoutError as exc:
                raise HandlerExecutionError(
                    "Model provider call timed out.",
                    code="PROVIDER_TIMEOUT",
                ) from exc
            except ProviderError as exc:
                raise HandlerExecutionError(
                    redact_text(exc.message, extra_secrets=self._extra_secrets),
                    code=exc.code,
                ) from exc

            if response.usage.known:
                if response.usage.total_tokens is not None:
                    tokens_used += response.usage.total_tokens
                elif response.usage.input_tokens or response.usage.output_tokens:
                    tokens_used += (response.usage.input_tokens or 0) + (
                        response.usage.output_tokens or 0
                    )

            assistant_text = response.content
            if assistant_text is None and response.structured_output is not None:
                assistant_text = canonical_json(response.structured_output)
            messages.append(ModelMessage(role=MessageRole.ASSISTANT, content=assistant_text))

            if response.stop_reason is ModelStopReason.TOOL_CALLS:
                mem_tcs = response.tool_calls
                mem_repeats = (
                    self._preflight_batch_repeats(
                        mem_tcs,
                        last_tool_sig=last_tool_sig,
                        repeated_count=repeated_count,
                        max_repeated=limits.max_repeated_tool_calls,
                    )
                    if (tool_calls + len(mem_tcs)) <= limits.max_tool_calls
                    else None
                )
                if mem_repeats is not None and self._can_parallelize_batch(step, ctx, mem_tcs):
                    last_tool_sig, repeated_count = mem_repeats[-1]
                    tool_calls += len(mem_tcs)
                    sem_mem = asyncio.Semaphore(self._max_parallel_tool_calls)

                    async def _run_mem(
                        order: int,
                        tc: ToolCallRequest,
                        *,
                        _sem: asyncio.Semaphore = sem_mem,
                        _iter: int = iteration,
                    ) -> tuple[
                        str,
                        dict[str, Any] | None,
                        str | None,
                        str | None,
                        AgentWaitingApproval | None,
                    ]:
                        async with _sem:
                            op_id = _derive_tool_operation_id(session_id, _iter, order)
                            return await self._authorize_and_run_tool(
                                step=step,
                                ctx=ctx,
                                tool_call=tc,
                                logical_operation_id=op_id,
                                step_run_id=ctx.step_executions[step.id].step_run_id,
                                max_result_bytes=limits.max_response_bytes,
                                effective_timeout=effective_timeout,
                                now=self._clock.now(),
                            )

                    mem_results = await asyncio.gather(
                        *[_run_mem(order, tc) for order, tc in enumerate(mem_tcs, start=1)]
                    )
                    for tc, (_status, t_res, t_err_code, t_err_msg, _waiting) in zip(
                        mem_tcs, mem_results, strict=True
                    ):
                        payload = (
                            t_res
                            if t_res is not None
                            else {"error_code": t_err_code, "error_message": t_err_msg}
                        )
                        messages.append(
                            ModelMessage(
                                role=MessageRole.TOOL,
                                content=canonical_json(payload),
                                tool_call_id=tc.call_id,
                                name=tc.tool_name,
                            )
                        )
                    continue

                for order, tc in enumerate(mem_tcs, start=1):
                    sig = compute_tool_call_signature(tc.tool_name, tc.arguments)
                    if sig == last_tool_sig:
                        repeated_count += 1
                    else:
                        last_tool_sig = sig
                        repeated_count = 1
                    if repeated_count > limits.max_repeated_tool_calls:
                        raise BudgetError(
                            f"Repeated tool-call limit ({limits.max_repeated_tool_calls}) "
                            f"exceeded for '{tc.tool_name}'.",
                            code="REPEATED_TOOL_CALL_LIMIT",
                        )
                    if tool_calls >= limits.max_tool_calls:
                        raise BudgetError(
                            f"Tool call limit ({limits.max_tool_calls}) exceeded.",
                            code="BUDGET_MAX_TOOL_CALLS",
                        )
                    tool_calls += 1
                    op_id = _derive_tool_operation_id(session_id, iteration, order)
                    (
                        _status,
                        t_res,
                        t_err_code,
                        t_err_msg,
                        _waiting,
                    ) = await self._authorize_and_run_tool(
                        step=step,
                        ctx=ctx,
                        tool_call=tc,
                        logical_operation_id=op_id,
                        step_run_id=ctx.step_executions[step.id].step_run_id,
                        max_result_bytes=limits.max_response_bytes,
                        effective_timeout=effective_timeout,
                        now=self._clock.now(),
                    )
                    payload = (
                        t_res
                        if t_res is not None
                        else {"error_code": t_err_code, "error_message": t_err_msg}
                    )
                    messages.append(
                        ModelMessage(
                            role=MessageRole.TOOL,
                            content=canonical_json(payload),
                            tool_call_id=tc.call_id,
                            name=tc.tool_name,
                        )
                    )
                continue

            if response.stop_reason is ModelStopReason.FINAL:
                if output_schema is not None:
                    candidate = response.structured_output
                    errors = (
                        ["Expected structured_output matching declared schema."]
                        if candidate is None
                        else _validate_structured_output(candidate, output_schema)
                    )
                    if errors:
                        consecutive_invalid += 1
                        if consecutive_invalid > limits.max_consecutive_invalid_responses:
                            raise HandlerExecutionError(
                                f"Agent exceeded invalid output limit: {errors}",
                                code="INVALID_AGENT_OUTPUT",
                                details={"errors": errors},
                            )
                        messages.append(
                            ModelMessage(
                                role=MessageRole.USER,
                                content=(
                                    "Invalid structured output: "
                                    + "; ".join(errors)
                                    + ". Please fix and retry."
                                ),
                            )
                        )
                        continue
                    assert candidate is not None
                    out_dict: dict[str, Any] = deep_thaw(candidate)
                    return out_dict
                if response.structured_output is not None:
                    out_structured: dict[str, Any] = deep_thaw(response.structured_output)
                    return out_structured
                return {"content": response.content or ""}

            raise HandlerExecutionError(
                response.error_message
                or f"Agent stopped with non-final reason '{response.stop_reason.value}'.",
                code=response.error_code or f"MODEL_STOP_{response.stop_reason.value.upper()}",
            )

        raise BudgetError(
            f"Agent iteration limit ({limits.max_agent_iterations}) exceeded.",
            code="BUDGET_MAX_ITERATIONS",
        )
