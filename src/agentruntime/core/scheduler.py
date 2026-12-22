"""Dependency-aware asynchronous DAG scheduler with bounded concurrency."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agentruntime.core.context import ExecutionResult, InMemoryRunContext, StepErrorRecord
from agentruntime.models.common import deep_thaw
from agentruntime.models.events import EventType
from agentruntime.models.execution import RunStatus, StepAttempt, StepStatus
from agentruntime.models.workflow import StepDefinition, StepType
from agentruntime.tools.registry import (
    FunctionRegistry,
    HandlerExecutionError,
    ToolRegistry,
    invoke_registered_handler,
)

if TYPE_CHECKING:
    from agentruntime.persistence.repositories import SQLitePersistence


class DAGScheduler:
    """Executes a validated deterministic DAG with bounded ``asyncio`` concurrency.

    Guarantees within a single in-memory run:
    - Each step is claimed and started at most once.
    - No step runs before all declared dependencies succeed.
    - Concurrency never exceeds the configured ``max_concurrency``.
    - Failed steps skip their transitive downstream dependents while unrelated
      independent branches continue and retain their outputs.
    - No busy-looping while awaiting active tasks.
    """

    def __init__(
        self,
        *,
        function_registry: FunctionRegistry,
        tool_registry: ToolRegistry,
        max_concurrency: int = 4,
        persistence: SQLitePersistence | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        self._functions = function_registry
        self._tools = tool_registry
        self._max_concurrency = max_concurrency
        self._persistence = persistence

    def _build_step_arguments(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
    ) -> dict[str, Any]:
        # Start from isolated copies of initial workflow inputs, then overlay
        # step static inputs, then resolve declared upstream output references.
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

    async def _run_step(
        self,
        step: StepDefinition,
        ctx: InMemoryRunContext,
    ) -> dict[str, Any]:
        arguments = self._build_step_arguments(step, ctx)
        if step.type is StepType.FUNCTION:
            assert step.function is not None
            entry = self._functions.get(step.function)
            return await invoke_registered_handler(
                name=entry.name,
                handler=entry.handler,
                is_async=entry.is_async,
                arguments=arguments,
                input_model=entry.input_model,
                output_model=entry.output_model,
            )
        if step.type is StepType.TOOL:
            assert step.tool is not None
            tool_entry = self._tools.get(step.tool)
            return await invoke_registered_handler(
                name=tool_entry.name,
                handler=tool_entry.handler,
                is_async=tool_entry.is_async,
                arguments=arguments,
                input_model=tool_entry.input_model,
                output_model=tool_entry.output_model,
            )
        raise HandlerExecutionError(
            f"Unsupported step type '{step.type.value}' in deterministic scheduler.",
            code="UNSUPPORTED_STEP_TYPE",
            details={"step_id": step.id, "step_type": step.type.value},
        )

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
    ) -> None:
        committed = None
        if self._persistence is not None:
            committed = await self._persistence.mark_step_skipped(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                step_id=step_id,
                reason=reason,
            )
        ctx.mark_step_skipped(step_id, reason=reason, committed_event=committed)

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
        ctx.complete_step_attempt_failed(
            step_id,
            attempt,
            error_code=error_code,
            error_message=error_message,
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

    async def execute(self, ctx: InMemoryRunContext, *, resuming: bool = False) -> ExecutionResult:
        """Execute all schedulable steps in ``ctx`` until completion or termination."""
        steps_by_id: dict[str, StepDefinition] = {step.id: step for step in ctx.workflow.steps}
        effective_concurrency = min(self._max_concurrency, ctx.workflow.runtime.max_concurrency)
        claimed: set[str] = {
            step.id
            for step in ctx.workflow.steps
            if ctx.get_step_status(step.id) not in {StepStatus.PENDING, StepStatus.READY}
        }
        in_flight: dict[asyncio.Task[dict[str, Any]], tuple[str, StepAttempt]] = {}

        if not resuming or ctx.run_status is RunStatus.PENDING:
            await self._transition_run(
                ctx,
                RunStatus.RUNNING,
                event_type=EventType.RUN_STARTED,
                payload={"max_concurrency": effective_concurrency, "resumed": resuming},
            )

        try:
            while True:
                # 1. Propagate failures/skips to any PENDING steps with a failed/skipped dep.
                skipped_any = True
                while skipped_any:
                    skipped_any = False
                    for step in ctx.workflow.steps:
                        if ctx.get_step_status(step.id) is not StepStatus.PENDING:
                            continue
                        for dep in step.depends_on:
                            dep_status = ctx.get_step_status(dep.step_id)
                            if dep_status in {StepStatus.FAILED, StepStatus.SKIPPED}:
                                await self._mark_step_skipped(
                                    ctx,
                                    step.id,
                                    reason=(
                                        f"Blocked by {dep_status.value} dependency '{dep.step_id}'."
                                    ),
                                )
                                skipped_any = True
                                break

                # 2. Promote PENDING steps whose dependencies all SUCCEEDED to READY.
                for step in ctx.workflow.steps:
                    if ctx.get_step_status(step.id) is not StepStatus.PENDING:
                        continue
                    if all(
                        ctx.get_step_status(dep.step_id) is StepStatus.SUCCEEDED
                        for dep in step.depends_on
                    ):
                        await self._mark_step_ready(ctx, step.id)

                # 3. Launch READY steps up to effective_concurrency (bounded task creation).
                for step in ctx.workflow.steps:
                    if len(in_flight) >= effective_concurrency:
                        break
                    if ctx.get_step_status(step.id) is StepStatus.READY and step.id not in claimed:
                        claimed.add(step.id)
                        attempt = await self._start_step_attempt(ctx, step.id)
                        task: asyncio.Task[dict[str, Any]] = asyncio.create_task(
                            self._run_step(step, ctx),
                            name=f"agentruntime:{ctx.run_id}:{step.id}",
                        )
                        in_flight[task] = (step.id, attempt)

                # 4. Exit when no active tasks remain.
                if not in_flight:
                    break

                # 5. Wait cleanly without busy-looping for at least one task to finish.
                done, _pending = await asyncio.wait(
                    in_flight.keys(),
                    return_when=asyncio.FIRST_COMPLETED,
                )

                for finished_task in done:
                    step_id, attempt = in_flight.pop(finished_task)
                    try:
                        output = finished_task.result()
                    except asyncio.CancelledError:
                        await self._mark_step_cancelled(ctx, step_id, attempt)
                    except HandlerExecutionError as exc:
                        await self._complete_step_failed(
                            ctx,
                            step_id,
                            attempt,
                            error_code=exc.code,
                            error_message=exc.message,
                        )
                    except Exception as exc:
                        await self._complete_step_failed(
                            ctx,
                            step_id,
                            attempt,
                            error_code="UNEXPECTED_HANDLER_ERROR",
                            error_message=f"{type(exc).__name__}: {exc}",
                        )
                    else:
                        await self._complete_step_succeeded(ctx, step_id, attempt, output)

            # Determine terminal run outcome.
            statuses = {step.id: ctx.get_step_status(step.id) for step in ctx.workflow.steps}
            if all(status is StepStatus.SUCCEEDED for status in statuses.values()):
                await self._transition_run(
                    ctx,
                    RunStatus.SUCCEEDED,
                    event_type=EventType.RUN_COMPLETED,
                    payload={"step_count": len(steps_by_id)},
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
            # Cancel awaiting tasks and wait for cleanup without falsely marking SUCCEEDED.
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
                        await self._complete_step_succeeded(ctx, step_id, attempt, task.result())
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
                if ctx.get_step_status(step.id) in {StepStatus.PENDING, StepStatus.READY}:
                    await self._mark_step_cancelled(ctx, step.id)
            await self._transition_run(
                ctx,
                RunStatus.CANCELLED,
                event_type=EventType.RUN_CANCELLED,
            )
            raise

        return ctx.build_result()
