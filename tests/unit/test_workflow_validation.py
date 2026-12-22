"""Unit tests for structural DAG validation and registry-dependent validation."""

from __future__ import annotations

import json

import pytest

from agentruntime.core import validate_workflow_registrations, validate_workflow_structure
from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models import (
    OutputRef,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)


def _fn(
    step_id: str,
    *,
    function: str = "fn.run",
    depends_on: tuple[StepDependency, ...] = (),
    outputs: tuple[str, ...] = (),
    input_refs: dict[str, OutputRef] | None = None,
) -> StepDefinition:
    return StepDefinition(
        id=step_id,
        type=StepType.FUNCTION,
        function=function,
        depends_on=depends_on,
        outputs=outputs,
        input_refs=input_refs or {},
    )


def _wf(*steps: StepDefinition) -> WorkflowDefinition:
    return WorkflowDefinition(name="test_wf", version="1.0.0", steps=steps)


@pytest.mark.unit
def test_single_step_workflow_valid() -> None:
    order = validate_workflow_structure(_wf(_fn("only", outputs=("res",))))
    assert order == ["only"]


@pytest.mark.unit
def test_linear_dependency_graph_valid() -> None:
    wf = _wf(
        _fn("c", depends_on=(StepDependency(step_id="b", required_output="mid"),)),
        _fn(
            "b", depends_on=(StepDependency(step_id="a", required_output="raw"),), outputs=("mid",)
        ),
        _fn("a", outputs=("raw",)),
    )
    assert validate_workflow_structure(wf) == ["a", "b", "c"]


@pytest.mark.unit
def test_diamond_dependency_graph_valid_with_ancestor_output_ref() -> None:
    wf = _wf(
        _fn("root", outputs=("seed",)),
        _fn(
            "left",
            depends_on=(StepDependency(step_id="root"),),
            input_refs={"seed": OutputRef(step_id="root", output_key="seed")},
            outputs=("l_out",),
        ),
        _fn(
            "right",
            depends_on=(StepDependency(step_id="root"),),
            input_refs={"seed": OutputRef(step_id="root", output_key="seed")},
            outputs=("r_out",),
        ),
        _fn(
            "join",
            depends_on=(StepDependency(step_id="left"), StepDependency(step_id="right")),
            input_refs={
                "seed": OutputRef(step_id="root", output_key="seed"),
                "l": OutputRef(step_id="left", output_key="l_out"),
                "r": OutputRef(step_id="right", output_key="r_out"),
            },
        ),
    )
    order = validate_workflow_structure(wf)
    assert order[0] == "root"
    assert order[-1] == "join"
    assert set(order[1:3]) == {"left", "right"}


@pytest.mark.unit
def test_multiple_independent_steps_valid() -> None:
    wf = _wf(_fn("a"), _fn("b"), _fn("c"))
    assert validate_workflow_structure(wf) == ["a", "b", "c"]


@pytest.mark.unit
def test_self_dependency_rejected() -> None:
    wf = _wf(_fn("a", depends_on=(StepDependency(step_id="a"),)))
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf)
    assert exc_info.value.code == "SELF_DEPENDENCY"


@pytest.mark.unit
def test_duplicate_step_id_rejected() -> None:
    wf = _wf(_fn("dup"), _fn("dup"))
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf)
    assert exc_info.value.code == "DUPLICATE_STEP_ID"


@pytest.mark.unit
def test_missing_dependency_rejected() -> None:
    wf = _wf(_fn("a", depends_on=(StepDependency(step_id="ghost"),)))
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf)
    assert exc_info.value.code == "MISSING_DEPENDENCY"


@pytest.mark.unit
def test_duplicate_dependency_edge_rejected() -> None:
    wf = _wf(
        _fn("a"),
        _fn("b", depends_on=(StepDependency(step_id="a"), StepDependency(step_id="a"))),
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf)
    assert exc_info.value.code == "DUPLICATE_DEPENDENCY"


@pytest.mark.unit
def test_disconnected_cyclic_component_rejected() -> None:
    wf = _wf(
        _fn("ok_1"),
        _fn("ok_2", depends_on=(StepDependency(step_id="ok_1"),)),
        _fn("cyc_a", depends_on=(StepDependency(step_id="cyc_b"),)),
        _fn("cyc_b", depends_on=(StepDependency(step_id="cyc_a"),)),
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf)
    assert exc_info.value.code == "CYCLE_DETECTED"
    assert exc_info.value.details["cycle_steps"] == ["cyc_a", "cyc_b"]


@pytest.mark.unit
def test_unsupported_step_type_rejected() -> None:
    raw = json.dumps(
        {
            "name": "bad_type",
            "version": "1.0.0",
            "steps": [{"id": "s1", "type": "shell"}],
        }
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        WorkflowDefinition.from_json(raw)
    assert exc_info.value.code == "SCHEMA_VALIDATION_ERROR"


@pytest.mark.unit
def test_invalid_and_unavailable_input_output_refs_rejected() -> None:
    # Self reference in input_refs
    wf_self = _wf(
        _fn("a", outputs=("x",), input_refs={"in": OutputRef(step_id="a", output_key="x")})
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf_self)
    assert exc_info.value.code == "INVALID_INPUT_REF"

    # Unknown step in input_refs
    wf_unknown = _wf(_fn("a", input_refs={"in": OutputRef(step_id="missing", output_key="x")}))
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf_unknown)
    assert exc_info.value.code == "INVALID_INPUT_REF"

    # Sibling (not ancestor) reference in input_refs
    wf_sibling = _wf(
        _fn("a", outputs=("x",)),
        _fn("b", input_refs={"in": OutputRef(step_id="a", output_key="x")}),
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf_sibling)
    assert exc_info.value.code == "UNAVAILABLE_OUTPUT_REF"

    # Dependency declares required_output not in upstream outputs
    wf_missing_dep_out = _wf(
        _fn("a", outputs=("x",)),
        _fn("b", depends_on=(StepDependency(step_id="a", required_output="nope"),)),
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf_missing_dep_out)
    assert exc_info.value.code == "UNAVAILABLE_OUTPUT_REF"

    # input_ref references key not declared in upstream outputs
    wf_missing_ref_out = _wf(
        _fn("a", outputs=("x",)),
        _fn(
            "b",
            depends_on=(StepDependency(step_id="a"),),
            input_refs={"val": OutputRef(step_id="a", output_key="missing_key")},
        ),
    )
    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_structure(wf_missing_ref_out)
    assert exc_info.value.code == "UNAVAILABLE_OUTPUT_REF"


@pytest.mark.unit
def test_registry_validation_is_separate_from_structural_validation() -> None:
    wf = _wf(
        StepDefinition(id="s1", type=StepType.FUNCTION, function="math.add"),
        StepDefinition(id="s2", type=StepType.TOOL, tool="repo.inspect"),
        StepDefinition(
            id="s3",
            type=StepType.AGENT,
            provider="mock",
            allowed_tools=("repo.read",),
            depends_on=(StepDependency(step_id="s1"), StepDependency(step_id="s2")),
        ),
    )

    # Structural validation succeeds with no registries at all.
    assert validate_workflow_structure(wf) == ["s1", "s2", "s3"]

    # Missing function
    with pytest.raises(WorkflowValidationError) as exc_fn:
        validate_workflow_registrations(
            wf,
            registered_functions=set(),
            registered_tools={"repo.inspect", "repo.read"},
            registered_providers={"mock"},
        )
    assert exc_fn.value.code == "UNKNOWN_HANDLER"

    # Missing tool
    with pytest.raises(WorkflowValidationError) as exc_tool:
        validate_workflow_registrations(
            wf,
            registered_functions={"math.add"},
            registered_tools={"repo.inspect"},
            registered_providers={"mock"},
        )
    assert exc_tool.value.code == "UNKNOWN_TOOL"

    # Missing provider
    with pytest.raises(WorkflowValidationError) as exc_prov:
        validate_workflow_registrations(
            wf,
            registered_functions={"math.add"},
            registered_tools={"repo.inspect", "repo.read"},
            registered_providers=set(),
        )
    assert exc_prov.value.code == "UNKNOWN_PROVIDER"

    # All registered succeeds
    validate_workflow_registrations(
        wf,
        registered_functions={"math.add"},
        registered_tools={"repo.inspect", "repo.read"},
        registered_providers={"mock"},
    )
