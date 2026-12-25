"""Safe bounded-loop unrolling and reusable subworkflow composition into DAGs.

Static bounded expansion preserves AgentRuntime's strongest guarantees without
introducing arbitrary graph cycles:
- Guaranteed termination (strict ``1 <= iterations <= max_iterations`` bound).
- Distinct, deterministic ``step_id`` (and therefore ``logical_operation_id``) per
  iteration so legitimate iterations never collide on idempotency keys while retries
  of the same interrupted iteration retain identical operation identity.
- Full compatibility with canonical hashing, crash recovery, replay, approvals, and
  Studio DAG visualization with zero persistence-schema changes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.workflow import (
    OutputRef,
    StepDefinition,
    StepDependency,
    WorkflowDefinition,
)

DEFAULT_MAX_LOOP_ITERATIONS = 100


def expand_bounded_loop(
    template: StepDefinition,
    *,
    iterations: int,
    prefix: str | None = None,
    max_iterations: int = DEFAULT_MAX_LOOP_ITERATIONS,
    depends_on: Sequence[StepDependency] = (),
    sequential: bool = True,
    iteration_input_key: str = "iteration_index",
) -> tuple[StepDefinition, ...]:
    """Expand a single step template into a bounded, deterministically named DAG sequence.

    Each generated step receives ``inputs[iteration_input_key] = i`` (0-indexed) and a
    unique ID ``f"{base_prefix}_iter_{i}"``. When ``sequential=True``, iteration ``i``
    depends on iteration ``i - 1``; when ``sequential=False``, all iterations fan out
    from ``depends_on`` in parallel (still subject to engine concurrency limits).
    """
    if max_iterations < 1:
        raise WorkflowValidationError(
            "max_iterations must be >= 1.",
            code="INVALID_LOOP_BOUND",
        )
    if iterations < 1 or iterations > max_iterations:
        raise WorkflowValidationError(
            f"Loop iterations ({iterations}) must be between 1 and {max_iterations}.",
            code="INVALID_LOOP_BOUND",
            details={"iterations": iterations, "max_iterations": max_iterations},
        )
    base_prefix = prefix if prefix is not None else template.id
    if not base_prefix or not base_prefix.replace("_", "").isalnum():
        raise WorkflowValidationError(
            f"Invalid loop prefix '{base_prefix}'.",
            code="INVALID_LOOP_PREFIX",
        )

    base_inputs: dict[str, Any] = dict(template.inputs)
    expanded: list[StepDefinition] = []
    prev_id: str | None = None

    for idx in range(iterations):
        step_id = f"{base_prefix}_iter_{idx}"
        step_inputs = dict(base_inputs)
        step_inputs[iteration_input_key] = idx
        if sequential and prev_id is not None:
            deps: tuple[StepDependency, ...] = (StepDependency(step_id=prev_id),)
        else:
            deps = tuple(depends_on)
        expanded.append(
            template.model_copy(
                update={
                    "id": step_id,
                    "depends_on": deps,
                    "inputs": step_inputs,
                }
            )
        )
        prev_id = step_id

    return tuple(expanded)


def compose_subworkflow(
    subworkflow: WorkflowDefinition,
    *,
    prefix: str,
    depends_on: Sequence[StepDependency] = (),
    input_overrides: Mapping[str, Any] | None = None,
) -> tuple[StepDefinition, ...]:
    """Namespace a reusable ``WorkflowDefinition`` into composable DAG steps.

    - All step IDs become ``f"{prefix}__{step.id}"``.
    - Internal ``depends_on`` and ``input_refs`` are rewritten to prefixed IDs.
    - Entry steps (those with no internal dependencies) inherit external ``depends_on``.
    - Optional ``input_overrides`` are merged into entry steps' inputs without mutating
      the source subworkflow definition.
    """
    if not prefix or not prefix.replace("_", "").isalnum():
        raise WorkflowValidationError(
            f"Invalid subworkflow prefix '{prefix}'.",
            code="INVALID_SUBWORKFLOW_PREFIX",
        )
    internal_ids = {step.id for step in subworkflow.steps}
    id_map = {step.id: f"{prefix}__{step.id}" for step in subworkflow.steps}
    ext_deps = tuple(depends_on)
    overrides = dict(input_overrides or {})

    composed: list[StepDefinition] = []
    for step in subworkflow.steps:
        is_entry = len(step.depends_on) == 0
        if is_entry:
            new_deps = ext_deps
        else:
            new_deps = tuple(
                dep.model_copy(update={"step_id": id_map[dep.step_id]})
                if dep.step_id in internal_ids
                else dep
                for dep in step.depends_on
            )
        new_refs: dict[str, OutputRef] = {
            name: (
                ref.model_copy(update={"step_id": id_map[ref.step_id]})
                if ref.step_id in internal_ids
                else ref
            )
            for name, ref in step.input_refs.items()
        }
        new_inputs = dict(step.inputs)
        if is_entry and overrides:
            new_inputs.update(overrides)
        composed.append(
            step.model_copy(
                update={
                    "id": id_map[step.id],
                    "depends_on": new_deps,
                    "input_refs": new_refs,
                    "inputs": new_inputs,
                }
            )
        )
    return tuple(composed)
