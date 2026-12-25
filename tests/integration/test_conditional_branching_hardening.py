"""Cycle 16 tests: conditional branching, join semantics, reconstruction, replay (IMP-030)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.reconstruction import reconstruct_run_context
from agentruntime.core.workflow import validate_workflow_structure
from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.events import EventType
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.workflow import (
    BranchCondition,
    ConditionOperator,
    WorkflowDefinition,
)
from agentruntime.replay.models import ReplayMode, ReplayVerificationStatus
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _allow(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="c16-policy",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


def test_backward_compatible_canonical_hash_without_when_or_join_policy() -> None:
    """Definitions omitting when/join_policy hash identically to pre-Cycle-12 JSON."""
    raw = {
        "name": "legacy_hash",
        "version": "1.0.0",
        "steps": [
            {"id": "s1", "type": "function", "function": "f1", "outputs": ["x"]},
            {
                "id": "s2",
                "type": "function",
                "function": "f2",
                "depends_on": [{"step_id": "s1"}],
            },
        ],
    }
    wf = Workflow.from_dict(raw).definition
    dumped = wf.model_dump(mode="json")
    assert "join_policy" not in dumped["steps"][0]
    assert "join_policy" not in dumped["steps"][1]
    assert "when" not in dumped["steps"][1]["depends_on"][0]
    # Re-parsing canonical JSON preserves hash identically.
    assert WorkflowDefinition.from_json(wf.canonical_json()).definition_hash() == (
        wf.definition_hash()
    )


def test_branch_condition_edge_cases() -> None:
    # bool vs int vs float canonical JSON strict equality
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.EQ, value=1).evaluate(
            {"k": True}
        )
        is False
    )
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.EQ, value=1).evaluate({"k": 1.0})
        is False
    )
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.NEQ, value=True).evaluate(
            {"k": 1}
        )
        is True
    )
    # Empty values & IN empty list
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.IN, value=[]).evaluate(
            {"k": "a"}
        )
        is False
    )
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.FALSY).evaluate({"k": ""})
        is True
    )
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.TRUTHY).evaluate({"k": []})
        is False
    )
    assert (
        BranchCondition(output_key="k", operator=ConditionOperator.EQ, value=None).evaluate(
            {"k": None}
        )
        is True
    )
    # Unsupported operator rejected
    with pytest.raises(ValueError):
        BranchCondition(output_key="k", operator="regex")  # type: ignore[arg-type]
    # Invalid join_policy on root step rejected
    bad = Workflow.from_dict(
        {
            "name": "bad_join",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "root",
                    "type": "function",
                    "function": "f",
                    "join_policy": "all_settled",
                }
            ],
        }
    )
    with pytest.raises(WorkflowValidationError, match="without any dependencies"):
        validate_workflow_structure(bad.definition)


@pytest.mark.asyncio
async def test_fan_in_all_settled_join_and_replay_reconstruction(tmp_path: Path) -> None:
    """Fan-in ALL_SETTLED join executes when one branch runs and one is unselected."""
    calls: list[str] = []

    def decide(_inp: dict[str, Any]) -> dict[str, Any]:
        calls.append("decide")
        return {"route": "left"}

    def left(_inp: dict[str, Any]) -> dict[str, Any]:
        calls.append("left")
        return {"val": "L"}

    def right(_inp: dict[str, Any]) -> dict[str, Any]:
        calls.append("right")
        return {"val": "R"}

    def join(_inp: dict[str, Any]) -> dict[str, Any]:
        calls.append("join")
        return {"joined": True}

    wf = Workflow.from_dict(
        {
            "name": "diamond_branch",
            "version": "1.0.0",
            "steps": [
                {"id": "decide", "type": "function", "function": "decide", "outputs": ["route"]},
                {
                    "id": "left",
                    "type": "function",
                    "function": "left",
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "route", "operator": "eq", "value": "left"},
                        }
                    ],
                    "outputs": ["val"],
                },
                {
                    "id": "right",
                    "type": "function",
                    "function": "right",
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "route", "operator": "eq", "value": "right"},
                        }
                    ],
                    "outputs": ["val"],
                },
                {
                    "id": "join",
                    "type": "function",
                    "function": "join",
                    "join_policy": "all_settled",
                    "depends_on": [{"step_id": "left"}, {"step_id": "right"}],
                    "outputs": ["joined"],
                },
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "join.db",
            security_policy=_allow("decide", "left", "right", "join"),
        )
    ) as svc:
        svc.functions.register("decide", decide)
        svc.functions.register("left", left)
        svc.functions.register("right", right)
        svc.functions.register("join", join)

        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert calls == ["decide", "left", "join"]
        assert res.step_statuses["right"] is StepStatus.SKIPPED
        assert res.step_statuses["join"] is StepStatus.SUCCEEDED

        # Reconstruction MUST succeed (regression test for RUN_STEP_STATE_INCONSISTENT bug).
        reconstructed = await reconstruct_run_context(svc.persistence, res.run_id)
        assert reconstructed.context.skipped_causes["right"] == "unselected_branch"

        # Replay MUST verify cleanly with ZERO live invocations.
        calls.clear()
        report = await svc.replay_run(res.run_id, mode=ReplayMode.FULL_RECORDED)
        assert report.verification_status is ReplayVerificationStatus.VERIFIED
        assert report.live_model_calls == 0
        assert report.live_tool_calls == 0
        assert calls == []

        # Event payload records structured skip_cause.
        skip_events = [e for e in res.events if e.event_type is EventType.STEP_SKIPPED]
        assert skip_events[0].payload.get("skip_cause") == "unselected_branch"


@pytest.mark.asyncio
async def test_all_settled_join_skips_when_all_unselected_and_when_branch_fails(
    tmp_path: Path,
) -> None:
    wf = Workflow.from_dict(
        {
            "name": "join_cases",
            "version": "1.0.0",
            "steps": [
                {"id": "decide", "type": "function", "function": "decide", "outputs": ["route"]},
                {
                    "id": "b1",
                    "type": "function",
                    "function": "b1",
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "route", "operator": "eq", "value": "one"},
                        }
                    ],
                },
                {
                    "id": "b2",
                    "type": "function",
                    "function": "b2",
                    "depends_on": [
                        {
                            "step_id": "decide",
                            "when": {"output_key": "route", "operator": "eq", "value": "two"},
                        }
                    ],
                },
                {
                    "id": "join",
                    "type": "function",
                    "function": "join",
                    "join_policy": "all_settled",
                    "depends_on": [{"step_id": "b1"}, {"step_id": "b2"}],
                },
            ],
        }
    ).definition

    # Case 1: no matching branch -> join skipped with all_branches_unselected, run succeeds.
    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "none_match.db",
            security_policy=_allow("decide", "b1", "b2", "join"),
        )
    ) as svc:
        svc.functions.register("decide", lambda _: {"route": "neither"})
        svc.functions.register("b1", lambda _: {"ok": True})
        svc.functions.register("b2", lambda _: {"ok": True})
        svc.functions.register("join", lambda _: {"ok": True})
        res = await svc.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert res.step_statuses["join"] is StepStatus.SKIPPED
        skip_map = {
            e.step_id: e.payload.get("skip_cause")
            for e in res.events
            if e.event_type is EventType.STEP_SKIPPED
        }
        assert skip_map["join"] == "all_branches_unselected"

    # Case 2: selected branch fails -> join skipped with failed_dependency, run fails.
    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "branch_fail_join.db",
            security_policy=_allow("decide", "b1", "b2", "join"),
        )
    ) as svc:
        svc.functions.register("decide", lambda _: {"route": "one"})
        svc.functions.register("b1", lambda _: (_ for _ in ()).throw(RuntimeError("selected boom")))
        svc.functions.register("b2", lambda _: {"ok": True})
        svc.functions.register("join", lambda _: {"ok": True})
        res = await svc.run(wf)
        assert res.status is RunStatus.FAILED
        assert res.step_statuses["b1"] is StepStatus.FAILED
        assert res.step_statuses["b2"] is StepStatus.SKIPPED
        assert res.step_statuses["join"] is StepStatus.SKIPPED
        skip_map = {
            e.step_id: e.payload.get("skip_cause")
            for e in res.events
            if e.event_type is EventType.STEP_SKIPPED
        }
        assert skip_map["b2"] == "unselected_branch"
        assert skip_map["join"] == "failed_dependency"


@pytest.mark.asyncio
async def test_missing_runtime_condition_output_fails_explicitly(tmp_path: Path) -> None:
    """If upstream succeeds without returning dep.when.output_key, fail instead of skipping."""
    wf = Workflow.from_dict(
        {
            "name": "missing_cond_out",
            "version": "1.0.0",
            "steps": [
                {"id": "src", "type": "function", "function": "src", "outputs": ["route"]},
                {
                    "id": "dst",
                    "type": "function",
                    "function": "dst",
                    "depends_on": [
                        {
                            "step_id": "src",
                            "when": {"output_key": "route", "operator": "eq", "value": "go"},
                        }
                    ],
                },
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "missing_out.db",
            security_policy=_allow("src", "dst"),
        )
    ) as svc:
        svc.functions.register("src", lambda _: {"other": 123})
        svc.functions.register("dst", lambda _: {"ok": True})
        res = await svc.run(wf)
        assert res.status is RunStatus.FAILED
        assert res.step_statuses["dst"] is StepStatus.FAILED
        assert res.errors[0].code == "MISSING_REQUIRED_OUTPUT"


@pytest.mark.recovery
def test_branch_decision_stable_after_crash_and_recovery(tmp_path: Path) -> None:
    """Branch decision committed before crash stays preserved on fresh-process recovery."""
    db_path = tmp_path / "branch_crash.db"
    sig = tmp_path / "sig_selected"
    counts_file = tmp_path / "counts.json"

    crash_script = f"""
import asyncio, json, os, time
from pathlib import Path
from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.models.tool import SideEffectCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

counts_file = Path({str(counts_file)!r})
sig = Path({str(sig)!r})
def bump(k):
    d = json.loads(counts_file.read_text()) if counts_file.exists() else {{}}
    d[k] = d.get(k, 0) + 1
    counts_file.write_text(json.dumps(d))

async def main():
    wf = Workflow.from_dict({{
        "name": "branch_crash",
        "version": "1.0.0",
        "steps": [
            {{"id": "d", "type": "function", "function": "d", "outputs": ["route"]}},
            {{
                "id": "sel",
                "type": "function",
                "function": "sel",
                "depends_on": [{{
                    "step_id": "d",
                    "when": {{"output_key": "route", "operator": "eq", "value": "sel"}},
                }}],
                "retry_policy": {{"max_attempts": 2}},
            }},
            {{
                "id": "unsel",
                "type": "function",
                "function": "unsel",
                "depends_on": [{{
                    "step_id": "d",
                    "when": {{"output_key": "route", "operator": "eq", "value": "unsel"}},
                }}],
            }},
            {{
                "id": "join",
                "type": "function",
                "function": "join",
                "join_policy": "all_settled",
                "depends_on": [{{"step_id": "sel"}}, {{"step_id": "unsel"}}],
            }},
        ],
    }}).definition
    policy = SecurityPolicy(
        policy_id="bp", version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW),),
    )
    async with ApplicationService(
        RuntimeConfiguration(database=Path({str(db_path)!r}), security_policy=policy)
    ) as svc:
        svc.functions.register("d", lambda _: (bump("d"), {{"route": "sel"}})[1])
        async def sel(_):
            bump("sel")
            sig.write_text("ready")
            await asyncio.sleep(30.0)
            return {{"ok": True}}
        svc.functions.register("sel", sel, side_effect=SideEffectCategory.PURE)
        svc.functions.register("unsel", lambda _: (bump("unsel"), {{"ok": False}})[1])
        svc.functions.register("join", lambda _: (bump("join"), {{"joined": True}})[1])
        t = asyncio.create_task(svc.run(wf, run_id="run-branch-crash"))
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

counts_file = Path({str(counts_file)!r})
def bump(k):
    d = json.loads(counts_file.read_text())
    d[k] = d.get(k, 0) + 1
    counts_file.write_text(json.dumps(d))

async def main():
    policy = SecurityPolicy(
        policy_id="bp", version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW),),
    )
    async with ApplicationService(
        RuntimeConfiguration(database=Path({str(db_path)!r}), security_policy=policy)
    ) as svc:
        svc.functions.register("d", lambda _: (bump("d"), {{"route": "unsel"}})[1])
        svc.functions.register("sel", lambda _: (bump("sel"), {{"ok": True}})[1],
                               side_effect=SideEffectCategory.PURE)
        svc.functions.register("unsel", lambda _: (bump("unsel"), {{"ok": False}})[1])
        svc.functions.register("join", lambda _: (bump("join"), {{"joined": True}})[1])
        res = await svc.resume_run("run-branch-crash")
        assert res.status.value == "succeeded", res.status
        assert res.step_statuses["unsel"].value == "skipped"
        assert res.step_statuses["join"].value == "succeeded"

asyncio.run(main())
"""
    r = subprocess.run([sys.executable, "-c", rec_script], capture_output=True, text=True)
    assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"
    assert json.loads(counts_file.read_text()) == {"d": 1, "sel": 2, "join": 1}
