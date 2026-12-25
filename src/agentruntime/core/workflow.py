"""Workflow structural DAG validation and registry-dependent validation."""

from __future__ import annotations

from collections import deque
from collections.abc import Set as AbstractSet

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.workflow import JoinPolicy, StepDefinition, StepType, WorkflowDefinition


def _compute_ancestors(
    topo_order: list[str],
    direct_deps: dict[str, set[str]],
) -> dict[str, set[str]]:
    ancestors: dict[str, set[str]] = {}
    for step_id in topo_order:
        step_ancestors: set[str] = set()
        for dep_id in direct_deps[step_id]:
            step_ancestors.add(dep_id)
            step_ancestors.update(ancestors[dep_id])
        ancestors[step_id] = step_ancestors
    return ancestors


def validate_workflow_structure(workflow: WorkflowDefinition) -> list[str]:
    """Validate a workflow DAG structurally without consulting any handler registry.

    Checks:
    - Unique step identifiers.
    - No self-dependencies.
    - No missing dependency references.
    - No duplicate dependency edges to the same upstream step.
    - Acyclicity across the entire graph (including disconnected components).
    - ``StepDependency.required_output`` references exist in the upstream step's ``outputs``.
    - ``StepDefinition.input_refs`` reference upstream ancestors (not self/unrelated/downstream)
      and reference keys declared in the upstream step's ``outputs``.

    Returns:
        Deterministic topological order of step IDs (preserving declaration order for ties).
    """
    steps_by_id: dict[str, StepDefinition] = {}
    step_order_index: dict[str, int] = {}

    for index, step in enumerate(workflow.steps):
        if step.id in steps_by_id:
            raise WorkflowValidationError(
                f"Duplicate step identifier: '{step.id}'.",
                code="DUPLICATE_STEP_ID",
                details={"step_id": step.id},
            )
        steps_by_id[step.id] = step
        step_order_index[step.id] = index

    direct_deps: dict[str, set[str]] = {step.id: set() for step in workflow.steps}
    dependents: dict[str, list[str]] = {step.id: [] for step in workflow.steps}
    in_degree: dict[str, int] = {step.id: 0 for step in workflow.steps}

    for step in workflow.steps:
        if step.join_policy is JoinPolicy.ALL_SETTLED and not step.depends_on:
            raise WorkflowValidationError(
                f"Step '{step.id}' uses join_policy='all_settled' without any dependencies.",
                code="INVALID_JOIN_POLICY",
                details={"step_id": step.id},
            )
        seen_deps: set[str] = set()
        for dep in step.depends_on:
            if dep.step_id == step.id:
                raise WorkflowValidationError(
                    f"Step '{step.id}' cannot depend on itself.",
                    code="SELF_DEPENDENCY",
                    details={"step_id": step.id},
                )
            if dep.step_id not in steps_by_id:
                raise WorkflowValidationError(
                    f"Step '{step.id}' depends on unknown step '{dep.step_id}'.",
                    code="MISSING_DEPENDENCY",
                    details={"step_id": step.id, "missing_dependency": dep.step_id},
                )
            if dep.step_id in seen_deps:
                raise WorkflowValidationError(
                    f"Step '{step.id}' declares duplicate dependency on '{dep.step_id}'.",
                    code="DUPLICATE_DEPENDENCY",
                    details={"step_id": step.id, "dependency": dep.step_id},
                )
            seen_deps.add(dep.step_id)
            direct_deps[step.id].add(dep.step_id)
            dependents[dep.step_id].append(step.id)
            in_degree[step.id] += 1

            if dep.required_output is not None:
                upstream = steps_by_id[dep.step_id]
                if dep.required_output not in upstream.outputs:
                    raise WorkflowValidationError(
                        f"Step '{step.id}' requires output '{dep.required_output}' from "
                        f"'{dep.step_id}', which is not declared in its outputs.",
                        code="UNAVAILABLE_OUTPUT_REF",
                        details={
                            "step_id": step.id,
                            "upstream_step_id": dep.step_id,
                            "output_key": dep.required_output,
                        },
                    )
            if dep.when is not None:
                upstream = steps_by_id[dep.step_id]
                if dep.when.output_key not in upstream.outputs:
                    raise WorkflowValidationError(
                        f"Step '{step.id}' branch condition references output "
                        f"'{dep.when.output_key}' from '{dep.step_id}', which is not declared "
                        "in its outputs.",
                        code="UNAVAILABLE_OUTPUT_REF",
                        details={
                            "step_id": step.id,
                            "upstream_step_id": dep.step_id,
                            "output_key": dep.when.output_key,
                        },
                    )

    # Kahn's algorithm detects cycles anywhere, including disconnected components.
    ready = deque(step.id for step in workflow.steps if in_degree[step.id] == 0)
    topo_order: list[str] = []

    while ready:
        current = ready.popleft()
        topo_order.append(current)
        for nxt in dependents[current]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                ready.append(nxt)

    if len(topo_order) != len(workflow.steps):
        cycle_nodes = sorted(
            (step_id for step_id, deg in in_degree.items() if deg > 0),
            key=lambda sid: step_order_index[sid],
        )
        raise WorkflowValidationError(
            f"Workflow contains cyclic dependencies involving steps: {cycle_nodes}.",
            code="CYCLE_DETECTED",
            details={"cycle_steps": cycle_nodes},
        )

    ancestors = _compute_ancestors(topo_order, direct_deps)

    for step in workflow.steps:
        for input_name, ref in step.input_refs.items():
            if ref.step_id == step.id:
                raise WorkflowValidationError(
                    f"Step '{step.id}' input '{input_name}' cannot reference itself.",
                    code="INVALID_INPUT_REF",
                    details={"step_id": step.id, "input_name": input_name, "ref_step": ref.step_id},
                )
            if ref.step_id not in steps_by_id:
                raise WorkflowValidationError(
                    f"Step '{step.id}' input '{input_name}' references unknown step "
                    f"'{ref.step_id}'.",
                    code="INVALID_INPUT_REF",
                    details={"step_id": step.id, "input_name": input_name, "ref_step": ref.step_id},
                )
            if ref.step_id not in ancestors[step.id]:
                raise WorkflowValidationError(
                    f"Step '{step.id}' input '{input_name}' references step '{ref.step_id}', "
                    f"which is not an upstream dependency.",
                    code="UNAVAILABLE_OUTPUT_REF",
                    details={
                        "step_id": step.id,
                        "input_name": input_name,
                        "ref_step": ref.step_id,
                    },
                )
            upstream = steps_by_id[ref.step_id]
            if ref.output_key not in upstream.outputs:
                raise WorkflowValidationError(
                    f"Step '{step.id}' input '{input_name}' references output '{ref.output_key}' "
                    f"from '{ref.step_id}', which is not declared in its outputs.",
                    code="UNAVAILABLE_OUTPUT_REF",
                    details={
                        "step_id": step.id,
                        "input_name": input_name,
                        "ref_step": ref.step_id,
                        "output_key": ref.output_key,
                    },
                )

    return topo_order


def validate_workflow_registrations(
    workflow: WorkflowDefinition,
    *,
    registered_functions: AbstractSet[str] = frozenset(),
    registered_tools: AbstractSet[str] = frozenset(),
    registered_providers: AbstractSet[str] = frozenset(),
) -> None:
    """Validate that all handlers, tools, and providers referenced by a workflow exist.

    Kept intentionally separate from ``validate_workflow_structure`` so definitions
    can be validated statically without initializing runtime registries.
    """
    for step in workflow.steps:
        if step.type is StepType.FUNCTION:
            assert step.function is not None
            if step.function not in registered_functions:
                raise WorkflowValidationError(
                    f"Step '{step.id}' references unregistered function '{step.function}'.",
                    code="UNKNOWN_HANDLER",
                    details={"step_id": step.id, "handler": step.function},
                )
        elif step.type is StepType.TOOL:
            assert step.tool is not None
            if step.tool not in registered_tools:
                raise WorkflowValidationError(
                    f"Step '{step.id}' references unregistered tool '{step.tool}'.",
                    code="UNKNOWN_TOOL",
                    details={"step_id": step.id, "tool": step.tool},
                )
        elif step.type is StepType.AGENT:
            assert step.provider is not None
            if step.provider not in registered_providers:
                raise WorkflowValidationError(
                    f"Step '{step.id}' references unregistered provider '{step.provider}'.",
                    code="UNKNOWN_PROVIDER",
                    details={"step_id": step.id, "provider": step.provider},
                )
            for allowed_tool in step.allowed_tools:
                if allowed_tool not in registered_tools:
                    raise WorkflowValidationError(
                        f"Step '{step.id}' allows unregistered tool '{allowed_tool}'.",
                        code="UNKNOWN_TOOL",
                        details={"step_id": step.id, "tool": allowed_tool},
                    )
