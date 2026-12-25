"""Safe bounded-loop unrolling and reusable subworkflow composition into DAGs.

Static bounded expansion preserves AgentRuntime's strongest guarantees without
introducing arbitrary graph cycles:
- Guaranteed termination (strict ``1 <= iterations <= max_iterations`` bound plus
  global node and dependency expansion caps preventing nested-expansion blowups).
- Distinct, deterministic ``step_id`` (and therefore ``logical_operation_id``) per
  iteration so legitimate iterations never collide on idempotency keys while retries
  of the same interrupted iteration retain identical operation identity.
- Re-validation through ``StepDefinition.model_validate()`` so ``StepId`` bounds,
  deep immutability, and ``inputs``/``input_refs`` disjointness remain strictly enforced.
- Full compatibility with canonical hashing, crash recovery, replay, approvals, and
  Studio DAG visualization with zero persistence-schema changes.

Scope note: this module provides **static** fixed-count bounded unrolling and reusable
DAG composition — not unrestricted cyclic graphs or unbounded data-dependent runtime loops.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.common import deep_thaw
from agentruntime.models.workflow import (
    OutputRef,
    StepDefinition,
    StepDependency,
    WorkflowDefinition,
)

DEFAULT_MAX_LOOP_ITERATIONS = 100
DEFAULT_MAX_TOTAL_STEPS = 250
DEFAULT_MAX_TOTAL_DEPENDENCIES = 1_000

_PREFIX_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")


def _validate_prefix(prefix: str, *, code: str, forbid_double_underscore: bool = False) -> None:
    if not prefix or not _PREFIX_RE.match(prefix):
        raise WorkflowValidationError(
            f"Invalid prefix '{prefix}': must match {_PREFIX_RE.pattern}.",
            code=code,
            details={"prefix": prefix},
        )
    if forbid_double_underscore and "__" in prefix:
        raise WorkflowValidationError(
            f"Invalid prefix '{prefix}': '__' is reserved as namespace separator.",
            code=code,
            details={"prefix": prefix},
        )


def _rebuild_validated_step(base: StepDefinition, updates: Mapping[str, Any]) -> StepDefinition:
    payload = base.model_dump(mode="json")
    payload.update(updates)
    try:
        return StepDefinition.model_validate(payload)
    except Exception as exc:
        raise WorkflowValidationError(
            f"Expanded step failed StepDefinition validation: {exc}",
            code="INVALID_EXPANDED_STEP",
        ) from exc


def validate_expansion_budget(
    steps: Sequence[StepDefinition],
    *,
    max_total_steps: int = DEFAULT_MAX_TOTAL_STEPS,
    max_total_dependencies: int = DEFAULT_MAX_TOTAL_DEPENDENCIES,
) -> None:
    """Enforce unique IDs and total node/edge limits across composed or nested DAGs."""
    if max_total_steps < 1 or max_total_dependencies < 0:
        raise WorkflowValidationError(
            "Expansion limits must be max_total_steps >= 1 and max_total_dependencies >= 0.",
            code="INVALID_EXPANSION_LIMIT",
        )
    if len(steps) > max_total_steps:
        raise WorkflowValidationError(
            f"Expanded workflow has {len(steps)} steps, exceeding "
            f"max_total_steps={max_total_steps}.",
            code="EXPANSION_LIMIT_EXCEEDED",
            details={"step_count": len(steps), "max_total_steps": max_total_steps},
        )
    seen_ids: set[str] = set()
    total_deps = 0
    for step in steps:
        if step.id in seen_ids:
            raise WorkflowValidationError(
                f"Duplicate generated step ID '{step.id}' during workflow expansion.",
                code="DUPLICATE_STEP_ID",
                details={"step_id": step.id},
            )
        seen_ids.add(step.id)
        total_deps += len(step.depends_on)
    if total_deps > max_total_dependencies:
        raise WorkflowValidationError(
            f"Expanded workflow has {total_deps} dependencies, exceeding "
            f"max_total_dependencies={max_total_dependencies}.",
            code="EXPANSION_LIMIT_EXCEEDED",
            details={
                "dependency_count": total_deps,
                "max_total_dependencies": max_total_dependencies,
            },
        )


def expand_bounded_loop(
    template: StepDefinition,
    *,
    iterations: int,
    prefix: str | None = None,
    max_iterations: int = DEFAULT_MAX_LOOP_ITERATIONS,
    max_total_steps: int = DEFAULT_MAX_TOTAL_STEPS,
    max_total_dependencies: int = DEFAULT_MAX_TOTAL_DEPENDENCIES,
    depends_on: Sequence[StepDependency] = (),
    sequential: bool = True,
    iteration_input_key: str = "iteration_index",
    carry_output_key: str | None = None,
    carry_input_key: str | None = None,
) -> tuple[StepDefinition, ...]:
    """Expand a step template into a bounded, deterministically named DAG sequence.

    Each generated step receives ``inputs[iteration_input_key] = i`` (0-indexed) and a
    unique ID ``f"{base_prefix}_iter_{i}"``. When ``sequential=True``, iteration ``i``
    depends on iteration ``i - 1``; when ``sequential=False``, all iterations fan out
    from ``depends_on`` in parallel (subject to engine concurrency limits).

    When ``carry_output_key`` and ``carry_input_key`` are both supplied with
    ``sequential=True``, iteration ``i > 0`` binds ``input_refs[carry_input_key]`` to
    iteration ``i - 1``'s ``carry_output_key`` output.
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
    if (carry_output_key is None) != (carry_input_key is None):
        raise WorkflowValidationError(
            "carry_output_key and carry_input_key must be provided together.",
            code="INVALID_LOOP_CARRY",
        )
    if carry_output_key is not None:
        if not sequential:
            raise WorkflowValidationError(
                "carry_output_key requires sequential=True.",
                code="INVALID_LOOP_CARRY",
            )
        if carry_output_key not in template.outputs:
            raise WorkflowValidationError(
                f"carry_output_key '{carry_output_key}' is not declared in template.outputs.",
                code="INVALID_LOOP_CARRY",
            )
    if iteration_input_key in template.input_refs:
        raise WorkflowValidationError(
            f"iteration_input_key '{iteration_input_key}' conflicts with template.input_refs.",
            code="INVALID_LOOP_INPUT",
        )

    base_prefix = prefix if prefix is not None else template.id
    _validate_prefix(base_prefix, code="INVALID_LOOP_PREFIX")

    base_inputs: dict[str, Any] = deep_thaw(template.inputs)
    base_refs: dict[str, dict[str, str]] = {
        k: v.model_dump(mode="json") for k, v in template.input_refs.items()
    }
    ext_deps = [dep.model_dump(mode="json") for dep in depends_on]
    expanded: list[StepDefinition] = []
    prev_id: str | None = None

    for idx in range(iterations):
        step_id = f"{base_prefix}_iter_{idx}"
        step_inputs = deep_thaw(base_inputs)
        step_inputs[iteration_input_key] = idx
        step_refs = dict(base_refs)
        if sequential and prev_id is not None:
            deps_payload = [StepDependency(step_id=prev_id).model_dump(mode="json")]
            if carry_output_key is not None and carry_input_key is not None:
                # Strip initial static seed on subsequent iterations so input_refs wins cleanly.
                step_inputs.pop(carry_input_key, None)
                step_refs[carry_input_key] = OutputRef(
                    step_id=prev_id, output_key=carry_output_key
                ).model_dump(mode="json")
        else:
            deps_payload = list(ext_deps)

        expanded.append(
            _rebuild_validated_step(
                template,
                {
                    "id": step_id,
                    "depends_on": deps_payload,
                    "inputs": step_inputs,
                    "input_refs": step_refs,
                },
            )
        )
        prev_id = step_id

    validate_expansion_budget(
        expanded,
        max_total_steps=max_total_steps,
        max_total_dependencies=max_total_dependencies,
    )
    return tuple(expanded)


def compose_subworkflow(
    subworkflow: WorkflowDefinition,
    *,
    prefix: str,
    depends_on: Sequence[StepDependency] = (),
    input_overrides: Mapping[str, Any] | None = None,
    max_total_steps: int = DEFAULT_MAX_TOTAL_STEPS,
    max_total_dependencies: int = DEFAULT_MAX_TOTAL_DEPENDENCIES,
) -> tuple[StepDefinition, ...]:
    """Namespace a reusable ``WorkflowDefinition`` into validated composable DAG steps.

    - All step IDs become ``f"{prefix}__{step.id}"`` (``"__"`` forbidden inside ``prefix``).
    - Internal ``depends_on`` (including ``when`` / ``required_output``) and ``input_refs``
      are rewritten to prefixed IDs.
    - Entry steps (those with no internal dependencies) inherit external ``depends_on``.
    - Optional ``input_overrides`` are merged into entry steps' inputs without mutating
      the source subworkflow definition, and validated against ``input_refs``.
    """
    _validate_prefix(
        prefix,
        code="INVALID_SUBWORKFLOW_PREFIX",
        forbid_double_underscore=True,
    )
    internal_ids = {step.id for step in subworkflow.steps}
    id_map = {step.id: f"{prefix}__{step.id}" for step in subworkflow.steps}
    ext_deps = [dep.model_dump(mode="json") for dep in depends_on]
    overrides = deep_thaw(dict(input_overrides or {}))

    composed: list[StepDefinition] = []
    for step in subworkflow.steps:
        is_entry = len(step.depends_on) == 0
        if is_entry:
            new_deps = list(ext_deps)
        else:
            new_deps = [
                (
                    dep.model_copy(update={"step_id": id_map[dep.step_id]})
                    if dep.step_id in internal_ids
                    else dep
                ).model_dump(mode="json")
                for dep in step.depends_on
            ]
        new_refs: dict[str, dict[str, str]] = {
            name: (
                ref.model_copy(update={"step_id": id_map[ref.step_id]})
                if ref.step_id in internal_ids
                else ref
            ).model_dump(mode="json")
            for name, ref in step.input_refs.items()
        }
        new_inputs = deep_thaw(step.inputs)
        if is_entry and overrides:
            new_inputs.update(deep_thaw(overrides))

        composed.append(
            _rebuild_validated_step(
                step,
                {
                    "id": id_map[step.id],
                    "depends_on": new_deps,
                    "input_refs": new_refs,
                    "inputs": new_inputs,
                },
            )
        )

    validate_expansion_budget(
        composed,
        max_total_steps=max_total_steps,
        max_total_dependencies=max_total_dependencies,
    )
    return tuple(composed)
