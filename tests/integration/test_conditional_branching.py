"""Cycle 12 tests: controlled conditional workflow branching (IMP-026)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.workflow import validate_workflow_structure
from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.workflow import BranchCondition, ConditionOperator, StepDependency
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _allow(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="branch-test",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


@pytest.mark.asyncio
async def test_true_and_false_branches_skip_unselected_downstream(tmp_path: Path) -> None:
    """Selected branch executes, unselected branch & its downstream skip, run succeeds."""
    executed: list[str] = []

    def classify(inp: dict[str, Any]) -> dict[str, Any]:
        executed.append("classify")
        return {"route": inp["target"]}

    def run_a(_inp: dict[str, Any]) -> dict[str, Any]:
        executed.append("branch_a")
        return {"out": "A"}

    def run_a_child(_inp: dict[str, Any]) -> dict[str, Any]:
        executed.append("branch_a_child")
        return {"out": "A2"}

    def run_b(_inp: dict[str, Any]) -> dict[str, Any]:
        executed.append("branch_b")
        return {"out": "B"}

    wf = Workflow.from_dict(
        {
            "name": "conditional_route",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "classify",
                    "type": "function",
                    "function": "classify",
                    "inputs": {"target": "fast"},
                    "outputs": ["route"],
                },
                {
                    "id": "branch_a",
                    "type": "function",
                    "function": "run_a",
                    "depends_on": [
                        {
                            "step_id": "classify",
                            "when": {
                                "output_key": "route",
                                "operator": "eq",
                                "value": "fast",
                            },
                        }
                    ],
                    "outputs": ["out"],
                },
                {
                    "id": "branch_a_child",
                    "type": "function",
                    "function": "run_a_child",
                    "depends_on": [{"step_id": "branch_a"}],
                    "outputs": ["out"],
                },
                {
                    "id": "branch_b",
                    "type": "function",
                    "function": "run_b",
                    "depends_on": [
                        {
                            "step_id": "classify",
                            "when": {
                                "output_key": "route",
                                "operator": "in",
                                "value": ["slow", "audit"],
                            },
                        }
                    ],
                    "outputs": ["out"],
                },
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "branch.db",
            security_policy=_allow("classify", "run_a", "run_a_child", "run_b"),
        )
    ) as svc:
        svc.functions.register("classify", classify)
        svc.functions.register("run_a", run_a)
        svc.functions.register("run_a_child", run_a_child)
        svc.functions.register("run_b", run_b)

        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert executed == ["classify", "branch_a", "branch_a_child"]
        assert res.step_statuses["branch_a"] is StepStatus.SUCCEEDED
        assert res.step_statuses["branch_a_child"] is StepStatus.SUCCEEDED
        assert res.step_statuses["branch_b"] is StepStatus.SKIPPED


@pytest.mark.asyncio
async def test_failure_in_selected_branch_fails_run(tmp_path: Path) -> None:
    wf = Workflow.from_dict(
        {
            "name": "conditional_fail",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "decide",
                    "type": "function",
                    "function": "decide",
                    "outputs": ["go"],
                },
                {
                    "id": "boom",
                    "type": "function",
                    "function": "boom",
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "go", "operator": "truthy"},
                        }
                    ],
                },
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "branch_fail.db",
            security_policy=_allow("decide", "boom"),
        )
    ) as svc:
        svc.functions.register("decide", lambda _inp: {"go": True})
        svc.functions.register(
            "boom",
            lambda _inp: (_ for _ in ()).throw(RuntimeError("selected branch failed")),
        )
        res = await svc.run(wf)
        assert res.status is RunStatus.FAILED
        assert res.step_statuses["boom"] is StepStatus.FAILED


def test_branch_condition_validation_and_strict_equality() -> None:
    # IN requires a list value.
    with pytest.raises(ValueError, match="list"):
        BranchCondition(output_key="x", operator=ConditionOperator.IN, value="not-a-list")

    # Canonical JSON equality distinguishes bool True from int 1.
    cond = BranchCondition(output_key="flag", operator=ConditionOperator.EQ, value=True)
    assert cond.evaluate({"flag": True}) is True
    assert cond.evaluate({"flag": 1}) is False
    assert cond.evaluate({}) is False

    # StepDependency omits "when" when None so existing workflow hashes remain stable.
    dep = StepDependency(step_id="upstream")
    assert "when" not in dep.model_dump(mode="json")

    # Validation rejects branch conditions targeting undeclared output keys.
    bad_wf = Workflow.from_dict(
        {
            "name": "bad_branch_ref",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "s1",
                    "type": "function",
                    "function": "f",
                    "outputs": ["known"],
                },
                {
                    "id": "s2",
                    "type": "function",
                    "function": "f",
                    "depends_on": [
                        {
                            "step_id": "s1",
                            "when": {"output_key": "missing", "operator": "truthy"},
                        }
                    ],
                },
            ],
        }
    )
    with pytest.raises(WorkflowValidationError, match="missing"):
        validate_workflow_structure(bad_wf.definition)
