"""Cycle 13 tests: bounded-loop unrolling and subworkflow composition (IMP-027)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.composition import compose_subworkflow, expand_bounded_loop
from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.execution import RunStatus
from agentruntime.models.workflow import (
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _allow(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="comp-test",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


@pytest.mark.asyncio
async def test_bounded_loop_executes_sequentially_with_distinct_identities(
    tmp_path: Path,
) -> None:
    seen: list[int] = []

    def record(inp: dict[str, Any]) -> dict[str, Any]:
        idx = int(inp["iteration_index"])
        seen.append(idx)
        return {"idx": idx}

    template = StepDefinition(
        id="work",
        type=StepType.FUNCTION,
        function="record",
        outputs=("idx",),
    )
    loop_steps = expand_bounded_loop(template, iterations=4, sequential=True)
    wf = WorkflowDefinition(name="loop_wf", version="1.0.0", steps=loop_steps)

    # Identical expansion yields identical canonical hash.
    wf2 = WorkflowDefinition(
        name="loop_wf",
        version="1.0.0",
        steps=expand_bounded_loop(template, iterations=4, sequential=True),
    )
    assert wf.definition_hash() == wf2.definition_hash()
    assert [s.id for s in loop_steps] == [
        "work_iter_0",
        "work_iter_1",
        "work_iter_2",
        "work_iter_3",
    ]

    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "loop.db", security_policy=_allow("record"))
    ) as svc:
        svc.functions.register("record", record)
        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert seen == [0, 1, 2, 3]


def test_bounded_loop_rejects_unbounded_or_zero_iterations() -> None:
    template = StepDefinition(id="work", type=StepType.FUNCTION, function="f")
    with pytest.raises(WorkflowValidationError, match="between 1 and"):
        expand_bounded_loop(template, iterations=0)
    with pytest.raises(WorkflowValidationError, match="between 1 and"):
        expand_bounded_loop(template, iterations=101)
    with pytest.raises(WorkflowValidationError, match="between 1 and"):
        expand_bounded_loop(template, iterations=5, max_iterations=4)


@pytest.mark.asyncio
async def test_compose_subworkflow_namespaces_and_chains_dependencies(tmp_path: Path) -> None:
    sub = Workflow.from_dict(
        {
            "name": "child_wf",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "fetch",
                    "type": "function",
                    "function": "fetch",
                    "outputs": ["value"],
                },
                {
                    "id": "transform",
                    "type": "function",
                    "function": "double",
                    "depends_on": [{"step_id": "fetch"}],
                    "input_refs": {"x": {"step_id": "fetch", "output_key": "value"}},
                    "outputs": ["result"],
                },
            ],
        }
    ).definition

    root_step = StepDefinition(id="init", type=StepType.FUNCTION, function="init", outputs=("ok",))
    child_a = compose_subworkflow(
        sub,
        prefix="sub_a",
        depends_on=(StepDependency(step_id="init"),),
        input_overrides={"seed": 5},
    )
    child_b = compose_subworkflow(
        sub,
        prefix="sub_b",
        depends_on=(StepDependency(step_id="sub_a__transform"),),
        input_overrides={"seed": 10},
    )
    wf = WorkflowDefinition(
        name="parent_wf",
        version="1.0.0",
        steps=(root_step, *child_a, *child_b),
    )

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "sub.db",
            security_policy=_allow("init", "fetch", "double"),
        )
    ) as svc:
        svc.functions.register("init", lambda _inp: {"ok": True})
        svc.functions.register("fetch", lambda inp: {"value": int(inp["seed"])})
        svc.functions.register("double", lambda inp: {"result": int(inp["x"]) * 2})

        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert res.outputs["sub_a__transform"]["result"] == 10
        assert res.outputs["sub_b__transform"]["result"] == 20
