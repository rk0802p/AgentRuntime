"""Deterministic in-memory workflow execution engine (Stage 2)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentruntime.core.context import ExecutionResult, InMemoryRunContext
from agentruntime.core.scheduler import DAGScheduler
from agentruntime.core.workflow import (
    validate_workflow_registrations,
    validate_workflow_structure,
)
from agentruntime.exceptions import AgentRuntimeError, WorkflowValidationError
from agentruntime.models.workflow import StepType, WorkflowDefinition
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry


class ExecutionEngine:
    """Runs validated deterministic DAG workflows using trusted local registries.

    Limitations in Stage 2:
    - All execution state and events are strictly **in-memory** (not durable).
    - Supports one active execution per engine instance at a time.
    - Agent steps (``StepType.AGENT``) are rejected prior to execution (planned Stage 7).
    - Automatic retries, approvals, policies, and MCP tools are not yet implemented.
    """

    def __init__(
        self,
        *,
        function_registry: FunctionRegistry | None = None,
        tool_registry: ToolRegistry | None = None,
        max_concurrency: int = 4,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        self.functions = function_registry if function_registry is not None else FunctionRegistry()
        self.tools = tool_registry if tool_registry is not None else ToolRegistry()
        self.max_concurrency = max_concurrency
        self._active = False

    def validate(self, workflow: WorkflowDefinition) -> list[str]:
        """Validate structure, Stage 2 supported step types, and handler registrations."""
        topo_order = validate_workflow_structure(workflow)
        for step in workflow.steps:
            if step.type is StepType.AGENT:
                raise WorkflowValidationError(
                    f"Step '{step.id}' uses unsupported step type 'agent' in Stage 2.",
                    code="UNSUPPORTED_STEP_TYPE",
                    details={"step_id": step.id, "step_type": step.type.value},
                )
        validate_workflow_registrations(
            workflow,
            registered_functions=self.functions.names(),
            registered_tools=self.tools.names(),
            registered_providers=frozenset(),
        )
        return topo_order

    async def run(
        self,
        workflow: WorkflowDefinition,
        *,
        inputs: Mapping[str, Any] | None = None,
        max_concurrency: int | None = None,
    ) -> ExecutionResult:
        """Validate and execute ``workflow`` in an isolated in-memory run context."""
        if self._active:
            raise AgentRuntimeError(
                "This ExecutionEngine instance is already executing a workflow.",
                code="ENGINE_BUSY",
            )
        self.validate(workflow)

        limit = self.max_concurrency if max_concurrency is None else max_concurrency
        if limit < 1:
            raise ValueError("max_concurrency must be >= 1.")

        self._active = True
        try:
            ctx = InMemoryRunContext(workflow=workflow, initial_inputs=inputs)
            scheduler = DAGScheduler(
                function_registry=self.functions,
                tool_registry=self.tools,
                max_concurrency=limit,
            )
            return await scheduler.execute(ctx)
        finally:
            self._active = False
