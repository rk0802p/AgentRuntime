"""Unit tests for workflow models, strict JSON parsing, and canonical hashing."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models import (
    ApprovalRequirement,
    ExecutionBudget,
    OutputRef,
    RetryPolicy,
    RuntimeConfig,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
    WorkflowVersion,
    canonical_json,
)


def _sample_workflow_dict() -> dict[str, object]:
    return {
        "name": "repo_review",
        "version": "1.0.0",
        "description": "Review repository changes",
        "runtime": {"max_concurrency": 4, "timeout_seconds": 120.0},
        "budget": {
            "max_model_calls": 10,
            "max_tool_calls": 15,
            "max_agent_iterations": 8,
            "max_total_tokens": 50000,
            "max_tool_output_bytes": 65536,
        },
        "steps": [
            {
                "id": "inspect",
                "type": "tool",
                "tool": "repo.inspect",
                "inputs": {"b": 2, "a": 1},
                "outputs": ["diff"],
            },
            {
                "id": "analyze",
                "type": "agent",
                "provider": "mock",
                "allowed_tools": ["repo.read_file", "repo.search"],
                "depends_on": [{"step_id": "inspect", "required_output": "diff"}],
                "input_refs": {"diff": {"step_id": "inspect", "output_key": "diff"}},
                "outputs": ["report"],
                "approval": "none",
            },
        ],
        "metadata": {"z": "last", "a": "first"},
    }


@pytest.mark.unit
def test_workflow_from_json_round_trip_preserves_semantics_and_hash() -> None:
    raw = json.dumps(_sample_workflow_dict())
    wf = WorkflowDefinition.from_json(raw)
    serialized = wf.to_json()
    wf2 = WorkflowDefinition.from_json(serialized)

    assert wf == wf2
    assert wf.definition_hash() == wf2.definition_hash()
    assert wf.steps[0].type is StepType.TOOL
    assert wf.steps[1].approval is ApprovalRequirement.NONE


@pytest.mark.unit
def test_workflow_hash_ignores_dict_key_ordering() -> None:
    d1 = _sample_workflow_dict()
    d2 = {
        "metadata": {"a": "first", "z": "last"},
        "steps": [
            {
                "outputs": ["diff"],
                "inputs": {"a": 1, "b": 2},
                "tool": "repo.inspect",
                "type": "tool",
                "id": "inspect",
            },
            {
                "approval": "none",
                "outputs": ["report"],
                "input_refs": {"diff": {"output_key": "diff", "step_id": "inspect"}},
                "depends_on": [{"required_output": "diff", "step_id": "inspect"}],
                "allowed_tools": ["repo.read_file", "repo.search"],
                "provider": "mock",
                "type": "agent",
                "id": "analyze",
            },
        ],
        "budget": {
            "max_tool_output_bytes": 65536,
            "max_total_tokens": 50000,
            "max_agent_iterations": 8,
            "max_tool_calls": 15,
            "max_model_calls": 10,
        },
        "runtime": {"timeout_seconds": 120.0, "max_concurrency": 4},
        "description": "Review repository changes",
        "version": "1.0.0",
        "name": "repo_review",
    }

    wf1 = WorkflowDefinition.model_validate(d1)
    wf2 = WorkflowDefinition.model_validate(d2)
    assert wf1.definition_hash() == wf2.definition_hash()


@pytest.mark.unit
def test_workflow_hash_preserves_sequence_order() -> None:
    base = WorkflowDefinition.model_validate(_sample_workflow_dict())

    # Reordering allowed_tools must produce a different hash.
    reordered_tools = base.model_copy(
        update={
            "steps": (
                base.steps[0],
                base.steps[1].model_copy(
                    update={"allowed_tools": ("repo.search", "repo.read_file")}
                ),
            )
        }
    )
    assert base.definition_hash() != reordered_tools.definition_hash()

    # Reordering steps must produce a different hash.
    reordered_steps = base.model_copy(update={"steps": (base.steps[1], base.steps[0])})
    assert base.definition_hash() != reordered_steps.definition_hash()

    # Changing a meaningful runtime config value must produce a different hash.
    changed_concurrency = base.model_copy(
        update={"runtime": RuntimeConfig(max_concurrency=2, timeout_seconds=120.0)}
    )
    assert base.definition_hash() != changed_concurrency.definition_hash()


@pytest.mark.unit
def test_workflow_version_runtime_fields_do_not_affect_definition_hash() -> None:
    wf = WorkflowDefinition.model_validate(_sample_workflow_dict())
    digest = wf.definition_hash()

    v1 = WorkflowVersion(
        id="wfv_1",
        name=wf.name,
        version=wf.version,
        definition=wf,
        definition_hash=digest,
        created_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    )
    v2 = WorkflowVersion(
        id="wfv_2",
        name=wf.name,
        version=wf.version,
        definition=wf,
        definition_hash=digest,
        created_at=datetime(2026, 6, 1, 12, 30, tzinfo=UTC),
    )
    assert v1.definition_hash == v2.definition_hash == digest

    with pytest.raises(ValidationError):
        WorkflowVersion(
            id="wfv_bad",
            name=wf.name,
            version=wf.version,
            definition=wf,
            definition_hash="0" * 64,
            created_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        )


@pytest.mark.unit
def test_workflow_models_are_immutable_and_forbid_unknown_fields() -> None:
    wf = WorkflowDefinition.model_validate(_sample_workflow_dict())
    with pytest.raises(ValidationError):
        wf.name = "other"  # type: ignore[misc]

    data = _sample_workflow_dict()
    data["unexpected_field"] = True
    with pytest.raises(WorkflowValidationError) as exc_info:
        WorkflowDefinition.from_json(json.dumps(data))
    assert exc_info.value.code == "SCHEMA_VALIDATION_ERROR"


@pytest.mark.unit
@pytest.mark.parametrize("bad_json", ["not-json", "[]", '{"a": NaN}', '{"a": Infinity}'])
def test_workflow_from_json_rejects_malformed_and_non_standard_json(bad_json: str) -> None:
    with pytest.raises(WorkflowValidationError) as exc_info:
        WorkflowDefinition.from_json(bad_json)
    assert exc_info.value.code == "INVALID_JSON"


@pytest.mark.unit
def test_invalid_limits_retry_and_budget_rejected() -> None:
    with pytest.raises(ValidationError):
        RuntimeConfig(max_concurrency=0)
    with pytest.raises(ValidationError):
        RuntimeConfig(timeout_seconds=-5.0)
    with pytest.raises(ValidationError):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValidationError):
        RetryPolicy(initial_delay_seconds=10.0, max_delay_seconds=5.0)
    with pytest.raises(ValidationError):
        RetryPolicy(backoff_multiplier=0.5)
    with pytest.raises(ValidationError):
        RetryPolicy(jitter_ratio=1.5)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_model_calls=-1)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_tool_calls=-1)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_agent_iterations=-1)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_total_tokens=0)
    with pytest.raises(ValidationError):
        ExecutionBudget(max_tool_output_bytes=0)


@pytest.mark.unit
def test_step_definition_type_field_consistency() -> None:
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.FUNCTION)
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.FUNCTION, function="f.run", tool="t.run")
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.TOOL)
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.TOOL, tool="t.run", provider="mock")
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.AGENT)
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.AGENT, provider="mock", tool="t.run")
    with pytest.raises(ValidationError):
        StepDefinition(id="s1", type=StepType.FUNCTION, function="f.run", outputs=("a", "a"))
    with pytest.raises(ValidationError):
        StepDefinition(
            id="s1",
            type=StepType.FUNCTION,
            function="f.run",
            depends_on=(StepDependency(step_id="s0"),),
            inputs={"x": 1},
            input_refs={"x": OutputRef(step_id="s0", output_key="x")},
        )


@pytest.mark.unit
def test_canonical_json_rejects_non_finite_and_naive_datetime() -> None:
    with pytest.raises(ValueError, match="Non-finite"):
        canonical_json({"x": float("nan")})
    with pytest.raises(ValueError, match="timezone-aware"):
        canonical_json({"ts": datetime(2026, 1, 1, 12, 0)})
    assert canonical_json({"b": 1, "a": [2, 1]}) == '{"a":[2,1],"b":1}'


@pytest.mark.unit
def test_nested_workflow_collections_are_immutable_and_hash_is_stable() -> None:
    wf = WorkflowDefinition(
        name="immut_wf",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.FUNCTION,
                function="f.run",
                inputs={"nested": {"k": 1}, "items": [1, 2]},
                depends_on=(),
            ),
        ),
        metadata={"m": {"x": 1}},
    )
    digest_before = wf.definition_hash()

    with pytest.raises(TypeError):
        wf.steps[0].inputs["nested"]["k"] = 999  # type: ignore[index]
    with pytest.raises(TypeError):
        wf.metadata["m"]["x"] = 42  # type: ignore[index]
    with pytest.raises(TypeError):
        wf.steps[0].input_refs["x"] = OutputRef(step_id="s0", output_key="y")  # type: ignore[index]
    assert isinstance(wf.steps[0].inputs["items"], tuple)
    assert wf.definition_hash() == digest_before


@pytest.mark.unit
def test_workflow_from_json_rejects_duplicate_keys_and_string_coercion() -> None:
    dup_json = (
        '{"name": "w", "version": "1.0.0", "steps": '
        '[{"id": "s1", "type": "function", "function": "f.run", '
        '"inputs": {"a": 1, "a": 2}}]}'
    )
    with pytest.raises(WorkflowValidationError) as exc_dup:
        WorkflowDefinition.from_json(dup_json)
    assert exc_dup.value.code == "INVALID_JSON"

    for bad_coercion in [
        '{"name": "w", "version": "1.0.0", "runtime": {"max_concurrency": "4"}, '
        '"steps": [{"id": "s1", "type": "function", "function": "f.run"}]}',
        '{"name": "w", "version": "1.0.0", "runtime": {"timeout_seconds": "10"}, '
        '"steps": [{"id": "s1", "type": "function", "function": "f.run"}]}',
        '{"name": "w", "version": "1.0.0", "runtime": {"max_concurrency": true}, '
        '"steps": [{"id": "s1", "type": "function", "function": "f.run"}]}',
    ]:
        with pytest.raises(WorkflowValidationError) as exc_c:
            WorkflowDefinition.from_json(bad_coercion)
        assert exc_c.value.code == "SCHEMA_VALIDATION_ERROR"
