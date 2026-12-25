"""Cycle 17 tests: hardened bounded loops, nested composition, budgets, recovery (IMP-031)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.composition import (
    compose_subworkflow,
    expand_bounded_loop,
    validate_expansion_budget,
)
from agentruntime.core.workflow import validate_workflow_structure
from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.workflow import (
    OutputRef,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.replay.models import ReplayMode, ReplayVerificationStatus
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _allow(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="c17-policy",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


def test_expanded_steps_stay_deeply_frozen_and_validate_step_id_and_overlaps() -> None:
    tmpl = StepDefinition(
        id="work",
        type=StepType.FUNCTION,
        function="f",
        inputs={"nested": {"a": 1}},
        outputs=("acc",),
    )
    expanded = expand_bounded_loop(tmpl, iterations=2, prefix="lp")
    assert isinstance(expanded[0].inputs, MappingProxyType)
    assert isinstance(expanded[0].inputs["nested"], MappingProxyType)

    # StepId > 64 chars must be rejected rather than silently bypassed via model_copy.
    with pytest.raises(WorkflowValidationError):
        expand_bounded_loop(tmpl, iterations=1, prefix="a" * 60)

    # input_overrides colliding with entry step input_refs must be rejected.
    sub = WorkflowDefinition(
        name="sub",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="entry",
                type=StepType.FUNCTION,
                function="f",
                input_refs={"x": OutputRef(step_id="upstream", output_key="v")},
            ),
        ),
    )
    with pytest.raises(WorkflowValidationError):
        compose_subworkflow(
            sub,
            prefix="s1",
            depends_on=(StepDependency(step_id="upstream"),),
            input_overrides={"x": 42},
        )

    # Reserved "__" inside prefix must be rejected.
    with pytest.raises(WorkflowValidationError, match="__"):
        compose_subworkflow(sub, prefix="bad__prefix")


def test_nested_composition_and_global_expansion_budget() -> None:
    base = WorkflowDefinition(
        name="inner",
        version="1.0.0",
        steps=(
            StepDefinition(id="a", type=StepType.FUNCTION, function="f", outputs=("v",)),
            StepDefinition(
                id="b",
                type=StepType.FUNCTION,
                function="f",
                depends_on=(StepDependency(step_id="a"),),
                input_refs={"inp": OutputRef(step_id="a", output_key="v")},
                outputs=("v",),
            ),
        ),
    )
    level1 = WorkflowDefinition(
        name="mid",
        version="1.0.0",
        steps=(
            *compose_subworkflow(base, prefix="p1"),
            *compose_subworkflow(
                base,
                prefix="p2",
                depends_on=(StepDependency(step_id="p1__b"),),
            ),
        ),
    )
    nested = compose_subworkflow(level1, prefix="top")
    assert [s.id for s in nested] == [
        "top__p1__a",
        "top__p1__b",
        "top__p2__a",
        "top__p2__b",
    ]
    assert validate_workflow_structure(
        WorkflowDefinition(name="nested", version="1.0.0", steps=nested)
    ) == ["top__p1__a", "top__p1__b", "top__p2__a", "top__p2__b"]

    # Exceeding global step cap fails cleanly.
    tmpl = StepDefinition(id="s", type=StepType.FUNCTION, function="f")
    with pytest.raises(WorkflowValidationError, match="max_total_steps"):
        expand_bounded_loop(tmpl, iterations=10, max_total_steps=5)

    # Duplicate generated IDs rejected.
    with pytest.raises(WorkflowValidationError, match="Duplicate"):
        validate_expansion_budget([tmpl, tmpl])

    # Exceeding global dependency cap rejected.
    with pytest.raises(WorkflowValidationError, match="max_total_dependencies"):
        expand_bounded_loop(tmpl, iterations=5, max_total_dependencies=2)


@pytest.mark.asyncio
async def test_bounded_loop_carry_outputs_distinct_operation_ids_and_partial_failure(
    tmp_path: Path,
) -> None:
    tmpl = StepDefinition(
        id="acc",
        type=StepType.FUNCTION,
        function="add_step",
        inputs={"val": 10},
        outputs=("val",),
    )
    steps = expand_bounded_loop(
        tmpl,
        iterations=3,
        prefix="sum",
        carry_output_key="val",
        carry_input_key="val",
    )
    wf = WorkflowDefinition(name="carried_loop", version="1.0.0", steps=steps)
    validate_workflow_structure(wf)

    seen_calls: list[tuple[int, int]] = []

    def add_step(inp: dict[str, Any]) -> dict[str, Any]:
        idx = int(inp["iteration_index"])
        cur = int(inp["val"])
        seen_calls.append((idx, cur))
        return {"val": cur + idx + 1}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "loop_carry.db",
            security_policy=_allow("add_step"),
        )
    ) as svc:
        svc.functions.register("add_step", add_step)
        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert seen_calls == [(0, 10), (1, 11), (2, 13)]
        assert res.outputs["sum_iter_2"]["val"] == 16
        # Distinct logical_operation_id per iteration.
        op_ids = {s.logical_operation_id for s in res.step_executions}
        assert len(op_ids) == 3

        # Partial replay check (zero live invocations).
        seen_calls.clear()
        rep = await svc.replay_run(res.run_id, mode=ReplayMode.FULL_RECORDED)
        assert rep.verification_status is ReplayVerificationStatus.VERIFIED
        assert seen_calls == []

    # Failure in intermediate iteration skips later iteration.
    def fail_mid(inp: dict[str, Any]) -> dict[str, Any]:
        if int(inp["iteration_index"]) == 1:
            raise RuntimeError("mid boom")
        return {"val": int(inp["val"]) + 1}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "loop_fail.db",
            security_policy=_allow("add_step"),
        )
    ) as svc:
        svc.functions.register("add_step", fail_mid)
        res = await svc.run(wf)
        assert res.status is RunStatus.FAILED
        assert res.step_statuses["sum_iter_0"] is StepStatus.SUCCEEDED
        assert res.step_statuses["sum_iter_1"] is StepStatus.FAILED
        assert res.step_statuses["sum_iter_2"] is StepStatus.SKIPPED


@pytest.mark.recovery
def test_bounded_loop_crash_recovery_resumes_at_interrupted_iteration(tmp_path: Path) -> None:
    db_path = tmp_path / "loop_crash.db"
    sig = tmp_path / "sig_iter1"
    counts = tmp_path / "counts.json"

    crash_script = f"""
import asyncio, json, os, time
from pathlib import Path
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.composition import expand_bounded_loop
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import RetryPolicy, StepDefinition, StepType, WorkflowDefinition
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

counts = Path({str(counts)!r})
sig = Path({str(sig)!r})
def bump(idx):
    d = json.loads(counts.read_text()) if counts.exists() else {{}}
    k = str(idx)
    d[k] = d.get(k, 0) + 1
    counts.write_text(json.dumps(d))

async def main():
    tmpl = StepDefinition(
        id="step",
        type=StepType.FUNCTION,
        function="work",
        inputs={{"val": 1}},
        outputs=("val",),
        retry_policy=RetryPolicy(max_attempts=2),
    )
    wf = WorkflowDefinition(
        name="loop_crash",
        version="1.0.0",
        steps=expand_bounded_loop(
            tmpl, iterations=3, prefix="lp",
            carry_output_key="val", carry_input_key="val",
        ),
    )
    policy = SecurityPolicy(
        policy_id="lc", version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW),),
    )
    async with ApplicationService(
        RuntimeConfiguration(database=Path({str(db_path)!r}), security_policy=policy)
    ) as svc:
        async def work(inp):
            idx = int(inp["iteration_index"])
            bump(idx)
            if idx == 1:
                sig.write_text("1")
                await asyncio.sleep(30.0)
            return {{"val": int(inp["val"]) * 2}}
        svc.functions.register("work", work, side_effect=SideEffectCategory.PURE)
        t = asyncio.create_task(svc.run(wf, run_id="run-loop-crash"))
        deadline = time.monotonic() + 10.0
        while not sig.exists():
            if time.monotonic() > deadline:
                raise TimeoutError()
            await asyncio.sleep(0.02)
        os._exit(9)
        await t

asyncio.run(main())
"""
    p = subprocess.run([sys.executable, "-c", crash_script], capture_output=True, text=True)
    assert p.returncode == 9, p.stderr

    rec_script = f"""
import asyncio, json
from pathlib import Path
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.models.tool import SideEffectCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

counts = Path({str(counts)!r})
def bump(idx):
    d = json.loads(counts.read_text())
    k = str(idx)
    d[k] = d.get(k, 0) + 1
    counts.write_text(json.dumps(d))

async def main():
    policy = SecurityPolicy(
        policy_id="lc", version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW),),
    )
    async with ApplicationService(
        RuntimeConfiguration(database=Path({str(db_path)!r}), security_policy=policy)
    ) as svc:
        async def work(inp):
            idx = int(inp["iteration_index"])
            bump(idx)
            return {{"val": int(inp["val"]) * 2}}
        svc.functions.register("work", work, side_effect=SideEffectCategory.PURE)
        res = await svc.resume_run("run-loop-crash")
        assert res.status.value == "succeeded", res.status
        assert res.outputs["lp_iter_2"]["val"] == 8, res.outputs

asyncio.run(main())
"""
    r = subprocess.run([sys.executable, "-c", rec_script], capture_output=True, text=True)
    assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"
    # Iteration 0 ran once, iteration 1 crashed & recovered (2), iteration 2 ran once.
    assert json.loads(counts.read_text()) == {"0": 1, "1": 2, "2": 1}
