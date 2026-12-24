"""Property-based verification suite using Hypothesis (Stage 12).

Workloads are intentionally bounded for local CPU-only development hardware.
Failing generated examples can be reproduced with Hypothesis's reported seed.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agentruntime.core.engine import ExecutionEngine
from agentruntime.core.state_machine import (
    ALLOWED_APPROVAL_TRANSITIONS,
    ALLOWED_RUN_TRANSITIONS,
    ALLOWED_STEP_TRANSITIONS,
    can_transition_approval,
    can_transition_run,
    can_transition_step,
    transition_approval,
    transition_run,
    transition_step,
)
from agentruntime.core.workflow import validate_workflow_structure
from agentruntime.exceptions import InvalidStateTransitionError, WorkflowValidationError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.common import canonical_json, sha256_hex
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.providers.mock import MockModelProvider, mock_tool_calls_response
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

pytestmark = [pytest.mark.unit]

_ALLOW_ALL = SecurityPolicy(
    policy_id="prop-allow",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


# ---------------------------------------------------------------------------
# 1. Random valid DAG generation + independent reference oracle
# ---------------------------------------------------------------------------


@st.composite
def random_dag(draw: st.DrawFn) -> tuple[WorkflowDefinition, dict[str, set[str]]]:
    """Generate a valid acyclic workflow DAG with diamonds, levels, and components."""
    n = draw(st.integers(min_value=1, max_value=10))
    deps_map: dict[str, set[str]] = {}
    steps: list[StepDefinition] = []
    for i in range(n):
        step_id = f"s{i}"
        possible_parents = [f"s{j}" for j in range(i)]
        chosen = draw(st.lists(st.sampled_from(possible_parents), unique=True)) if i > 0 else []
        deps_map[step_id] = set(chosen)
        steps.append(
            StepDefinition(
                id=step_id,
                type=StepType.FUNCTION,
                function="prop.compute",
                depends_on=tuple(StepDependency(step_id=p) for p in sorted(chosen)),
                outputs=("val",),
                inputs={"node": i},
            )
        )
    wf = WorkflowDefinition(name="prop_dag", version="1.0.0", steps=tuple(steps))
    return wf, deps_map


@settings(max_examples=25, deadline=None)
@given(dag=random_dag(), max_concurrency=st.integers(min_value=1, max_value=4))
def test_property_random_dag_respects_ordering_oracle_and_concurrency(
    dag: tuple[WorkflowDefinition, dict[str, set[str]]],
    max_concurrency: int,
) -> None:
    """Every random DAG executes each node once, in valid order, within concurrency bound."""
    wf, deps_map = dag
    order: list[str] = []
    call_counts: dict[str, int] = {}

    def compute(inp: dict[str, Any]) -> dict[str, Any]:
        sid = f"s{inp['node']}"
        call_counts[sid] = call_counts.get(sid, 0) + 1
        order.append(sid)
        return {"val": inp["node"] * 2 + 1}

    fn_reg = FunctionRegistry()
    fn_reg.register("prop.compute", compute, side_effect=SideEffectCategory.PURE)
    engine = ExecutionEngine(
        function_registry=fn_reg,
        max_concurrency=max_concurrency,
        security_policy=_ALLOW_ALL,
    )
    res = asyncio.run(engine.run(wf))

    assert res.status is RunStatus.SUCCEEDED
    # Oracle: every step executed exactly once
    assert set(call_counts.keys()) == set(deps_map.keys())
    assert all(c == 1 for c in call_counts.values())
    # Oracle: deterministic output matches independent computation
    for sid in deps_map:
        idx = int(sid[1:])
        assert res.outputs[sid]["val"] == idx * 2 + 1
    # Oracle: topological ordering respected
    pos = {sid: i for i, sid in enumerate(order)}
    for sid, parents in deps_map.items():
        for p in parents:
            assert pos[p] < pos[sid], f"{p} must finish before {sid}"
    # Oracle: concurrency bound never exceeded
    assert res.max_observed_concurrency <= max_concurrency


# ---------------------------------------------------------------------------
# 2. Invalid graph generation (cycles, self-deps, missing deps, bad refs)
# ---------------------------------------------------------------------------


@settings(max_examples=25, deadline=None)
@given(n=st.integers(min_value=2, max_value=8))
def test_property_cycle_always_rejected(n: int) -> None:
    """Any directed cycle of length 2..8 must raise WorkflowValidationError."""
    steps = tuple(
        StepDefinition(
            id=f"c{i}",
            type=StepType.FUNCTION,
            function="prop.noop",
            depends_on=(StepDependency(step_id=f"c{(i - 1) % n}"),),
        )
        for i in range(n)
    )
    wf = WorkflowDefinition(name="cycle_wf", version="1.0.0", steps=steps)
    with pytest.raises(WorkflowValidationError):
        validate_workflow_structure(wf)


@settings(max_examples=20, deadline=None)
@given(idx=st.integers(min_value=0, max_value=20))
def test_property_self_dependency_always_rejected(idx: int) -> None:
    """A step depending on itself is always rejected."""
    sid = f"self_{idx}"
    wf = WorkflowDefinition(
        name="self_dep",
        version="1.0.0",
        steps=(
            StepDefinition(
                id=sid,
                type=StepType.FUNCTION,
                function="prop.noop",
                depends_on=(StepDependency(step_id=sid),),
            ),
        ),
    )
    with pytest.raises(WorkflowValidationError):
        validate_workflow_structure(wf)


@settings(max_examples=20, deadline=None)
@given(missing_name=st.from_regex(r"^[a-z][a-z0-9_]{0,11}$", fullmatch=True))
def test_property_missing_dependency_always_rejected(missing_name: str) -> None:
    """A dependency referencing a nonexistent step is always rejected."""
    step_id = "existing_step"
    if missing_name == step_id:
        missing_name = "other_missing_step"
    wf = WorkflowDefinition(
        name="missing_dep",
        version="1.0.0",
        steps=(
            StepDefinition(
                id=step_id,
                type=StepType.FUNCTION,
                function="prop.noop",
                depends_on=(StepDependency(step_id=missing_name),),
            ),
        ),
    )
    with pytest.raises(WorkflowValidationError):
        validate_workflow_structure(wf)


# ---------------------------------------------------------------------------
# 3. State-machine transition properties
# ---------------------------------------------------------------------------


@settings(max_examples=60, deadline=None)
@given(
    cur=st.sampled_from(list(RunStatus)),
    nxt=st.sampled_from(list(RunStatus)),
)
def test_property_run_state_machine_invariants(cur: RunStatus, nxt: RunStatus) -> None:
    """Terminal run states never reopen; waiting states never jump directly to SUCCEEDED."""
    allowed = nxt in ALLOWED_RUN_TRANSITIONS[cur]
    assert can_transition_run(cur, nxt) is allowed
    if cur in {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}:
        assert not allowed
    if cur in {
        RunStatus.WAITING_APPROVAL,
        RunStatus.WAITING_RETRY,
        RunStatus.WAITING_RECONCILIATION,
    }:
        assert nxt is not RunStatus.SUCCEEDED or not allowed
    if allowed:
        assert transition_run(cur, nxt) is nxt
    else:
        with pytest.raises(InvalidStateTransitionError):
            transition_run(cur, nxt)


@settings(max_examples=60, deadline=None)
@given(
    cur=st.sampled_from(list(StepStatus)),
    nxt=st.sampled_from(list(StepStatus)),
)
def test_property_step_state_machine_invariants(cur: StepStatus, nxt: StepStatus) -> None:
    """Terminal step states never reopen; UNKNOWN_OUTCOME never transitions to CANCELLED."""
    allowed = nxt in ALLOWED_STEP_TRANSITIONS[cur]
    assert can_transition_step(cur, nxt) is allowed
    if cur in {
        StepStatus.SUCCEEDED,
        StepStatus.FAILED,
        StepStatus.SKIPPED,
        StepStatus.CANCELLED,
    }:
        assert not allowed
    if cur is StepStatus.UNKNOWN_OUTCOME:
        assert not can_transition_step(cur, StepStatus.CANCELLED)
    if allowed:
        assert transition_step(cur, nxt) is nxt
    else:
        with pytest.raises(InvalidStateTransitionError):
            transition_step(cur, nxt)


@settings(max_examples=40, deadline=None)
@given(
    cur=st.sampled_from(list(ApprovalStatus)),
    nxt=st.sampled_from(list(ApprovalStatus)),
)
def test_property_approval_state_machine_terminal_lock(
    cur: ApprovalStatus, nxt: ApprovalStatus
) -> None:
    """Terminal approval states (APPROVED, REJECTED, EXPIRED, CANCELLED) never change."""
    allowed = nxt in ALLOWED_APPROVAL_TRANSITIONS[cur]
    assert can_transition_approval(cur, nxt) is allowed
    if cur is not ApprovalStatus.REQUESTED:
        assert not allowed
    if allowed:
        assert transition_approval(cur, nxt) is nxt
    else:
        with pytest.raises(InvalidStateTransitionError):
            transition_approval(cur, nxt)


# ---------------------------------------------------------------------------
# 4. Canonical serialization & idempotency hash properties
# ---------------------------------------------------------------------------

_json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1_000_000, max_value=1_000_000),
    st.text(max_size=20),
)
_json_dicts = st.dictionaries(
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1, max_size=8),
    _json_scalars,
    max_size=8,
)


@settings(max_examples=50, deadline=None)
@given(payload=_json_dicts)
def test_property_canonical_hash_invariant_under_key_reordering(payload: dict[str, Any]) -> None:
    """Reversing dictionary key insertion order produces identical canonical JSON & SHA-256."""
    reversed_payload = dict(reversed(list(payload.items())))
    assert canonical_json(payload) == canonical_json(reversed_payload)
    assert sha256_hex(payload) == sha256_hex(reversed_payload)


@settings(max_examples=40, deadline=None)
@given(
    payload=_json_dicts,
    extra_val=st.text(min_size=1, max_size=10),
)
def test_property_canonical_hash_detects_modified_payload(
    payload: dict[str, Any], extra_val: str
) -> None:
    """Adding a distinct field changes the canonical SHA-256 digest."""
    modified = dict(payload)
    modified["__stage12_marker__"] = extra_val
    assert sha256_hex(payload) != sha256_hex(modified)


# ---------------------------------------------------------------------------
# 5. Hard agent budget enforcement properties
# ---------------------------------------------------------------------------


@settings(max_examples=12, deadline=None)
@given(
    max_model_calls=st.integers(min_value=1, max_value=4),
    max_tool_calls=st.integers(min_value=1, max_value=4),
    max_iterations=st.integers(min_value=1, max_value=4),
)
def test_property_agent_hard_budgets_never_exceeded(
    tmp_path_factory: pytest.TempPathFactory,
    max_model_calls: int,
    max_tool_calls: int,
    max_iterations: int,
) -> None:
    """A runaway looping agent never exceeds max_model_calls, max_tool_calls, or iterations."""
    from agentruntime import Runtime

    async def _run() -> None:
        db_dir = tmp_path_factory.mktemp("budget_prop")
        db_path = db_dir / "b.db"
        tool_calls = 0

        def noop(inp: dict[str, Any]) -> dict[str, Any]:
            nonlocal tool_calls
            tool_calls += 1
            return {"ok": True, "n": tool_calls}

        tools = ToolRegistry()
        tools.register("prop.noop", noop, side_effect=SideEffectCategory.PURE)
        # Distinct args each call to bypass repeated-tool-call stop and hit budget caps directly.
        seq = [
            mock_tool_calls_response([(f"c{i}", "prop.noop", {"i": i})])
            for i in range(max(max_model_calls, max_tool_calls, max_iterations) + 3)
        ]
        provider = MockModelProvider(seq, name="loop", repeat_last=True)

        wf = WorkflowDefinition(
            name="budget_prop",
            version="1.0.0",
            budget=ExecutionBudget(
                max_model_calls=max_model_calls,
                max_tool_calls=max_tool_calls,
                max_agent_iterations=max_iterations,
            ),
            steps=(
                StepDefinition(
                    id="agent",
                    type=StepType.AGENT,
                    provider="loop",
                    allowed_tools=("prop.noop",),
                    inputs={"task": "loop"},
                ),
            ),
        )
        async with Runtime(
            database=db_path,
            tool_registry=tools,
            security_policy=_ALLOW_ALL,
        ) as rt:
            rt.service.providers.register("loop", provider, default_model="m1")
            res = await rt.run(wf)
            assert res.status is RunStatus.FAILED
            assert provider.call_count <= max_model_calls
            assert tool_calls <= max_tool_calls
            assert provider.call_count <= max_iterations

    asyncio.run(_run())
