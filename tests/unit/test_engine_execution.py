"""Comprehensive tests for Stage 2 deterministic execution engine and scheduler."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from pydantic import BaseModel

from agentruntime.core import ExecutionEngine
from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models import (
    EventType,
    OutputRef,
    RunStatus,
    RuntimeConfig,
    SideEffectCategory,
    StepDefinition,
    StepDependency,
    StepStatus,
    StepType,
    WorkflowDefinition,
)
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools import FunctionRegistry, HandlerExecutionError, ToolRegistry

_TEST_ALLOW_ALL = SecurityPolicy(
    policy_id="test-allow-all",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


def _fn_step(
    step_id: str,
    function: str,
    *,
    depends_on: tuple[StepDependency, ...] = (),
    inputs: dict[str, Any] | None = None,
    input_refs: dict[str, OutputRef] | None = None,
    outputs: tuple[str, ...] = (),
) -> StepDefinition:
    return StepDefinition(
        id=step_id,
        type=StepType.FUNCTION,
        function=function,
        depends_on=depends_on,
        inputs=inputs or {},
        input_refs=input_refs or {},
        outputs=outputs,
    )


def _wf(
    *steps: StepDefinition,
    max_concurrency: int = 4,
    name: str = "stage2_wf",
) -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        runtime=RuntimeConfig(max_concurrency=max_concurrency),
        steps=steps,
    )


def _assert_events_well_formed(result: Any) -> None:
    seqs = [e.sequence for e in result.events]
    assert seqs == list(range(1, len(seqs) + 1))
    assert all(e.run_id == result.run_id for e in result.events)
    terminal_step_events = [
        e
        for e in result.events
        if e.event_type
        in {
            EventType.STEP_COMPLETED,
            EventType.STEP_FAILED,
            EventType.STEP_SKIPPED,
            EventType.STEP_CANCELLED,
        }
    ]
    seen_step_ids = [e.step_id for e in terminal_step_events]
    assert len(seen_step_ids) == len(set(seen_step_ids)), "Duplicate step terminal events!"


@pytest.mark.integration
async def test_01_single_step_workflow() -> None:
    funcs = FunctionRegistry()
    funcs.register("math.double", lambda inp: {"value": inp["x"] * 2})
    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)

    wf = _wf(_fn_step("s1", "math.double", inputs={"x": 21}, outputs=("value",)))
    result = await engine.run(wf)

    assert result.status is RunStatus.SUCCEEDED
    assert result.outputs["s1"]["value"] == 42
    assert result.step_statuses["s1"] is StepStatus.SUCCEEDED
    assert result.max_observed_concurrency == 1
    _assert_events_well_formed(result)


@pytest.mark.integration
async def test_02_linear_three_step_workflow_and_output_propagation() -> None:
    order: list[str] = []
    funcs = FunctionRegistry()

    def s1(inp: dict[str, Any]) -> dict[str, Any]:
        order.append("s1")
        return {"v": inp["seed"] + 1}

    def s2(inp: dict[str, Any]) -> dict[str, Any]:
        order.append("s2")
        return {"v": inp["prev"] * 10}

    def s3(inp: dict[str, Any]) -> dict[str, Any]:
        order.append("s3")
        return {"final": inp["prev"] - 5}

    funcs.register("step.one", s1)
    funcs.register("step.two", s2)
    funcs.register("step.three", s3)

    wf = _wf(
        _fn_step("a", "step.one", outputs=("v",)),
        _fn_step(
            "b",
            "step.two",
            depends_on=(StepDependency(step_id="a", required_output="v"),),
            input_refs={"prev": OutputRef(step_id="a", output_key="v")},
            outputs=("v",),
        ),
        _fn_step(
            "c",
            "step.three",
            depends_on=(StepDependency(step_id="b", required_output="v"),),
            input_refs={"prev": OutputRef(step_id="b", output_key="v")},
            outputs=("final",),
        ),
    )

    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)
    result = await engine.run(wf, inputs={"seed": 4})

    assert result.status is RunStatus.SUCCEEDED
    assert order == ["s1", "s2", "s3"]
    assert result.outputs["c"]["final"] == 45
    _assert_events_well_formed(result)


@pytest.mark.integration
async def test_03_diamond_dependency_graph_with_isolation() -> None:
    funcs = FunctionRegistry()

    def root(_inp: dict[str, Any]) -> dict[str, Any]:
        return {"items": [1, 2, 3]}

    def left(inp: dict[str, Any]) -> dict[str, Any]:
        # Mutate received list; must NOT leak into sibling branch or root output.
        inp["items"].append(999)
        return {"left_sum": sum(inp["items"])}

    def right(inp: dict[str, Any]) -> dict[str, Any]:
        return {"right_sum": sum(inp["items"])}

    def join(inp: dict[str, Any]) -> dict[str, Any]:
        return {"combined": inp["l"] + inp["r"]}

    funcs.register("d.root", root)
    funcs.register("d.left", left)
    funcs.register("d.right", right)
    funcs.register("d.join", join)

    wf = _wf(
        _fn_step("root", "d.root", outputs=("items",)),
        _fn_step(
            "left",
            "d.left",
            depends_on=(StepDependency(step_id="root"),),
            input_refs={"items": OutputRef(step_id="root", output_key="items")},
            outputs=("left_sum",),
        ),
        _fn_step(
            "right",
            "d.right",
            depends_on=(StepDependency(step_id="root"),),
            input_refs={"items": OutputRef(step_id="root", output_key="items")},
            outputs=("right_sum",),
        ),
        _fn_step(
            "join",
            "d.join",
            depends_on=(StepDependency(step_id="left"), StepDependency(step_id="right")),
            input_refs={
                "l": OutputRef(step_id="left", output_key="left_sum"),
                "r": OutputRef(step_id="right", output_key="right_sum"),
            },
            outputs=("combined",),
        ),
    )

    result = await ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL).run(wf)
    assert result.status is RunStatus.SUCCEEDED
    assert result.outputs["root"]["items"] == (1, 2, 3)
    assert result.outputs["left"]["left_sum"] == 1005
    assert result.outputs["right"]["right_sum"] == 6
    assert result.outputs["join"]["combined"] == 1011
    _assert_events_well_formed(result)


@pytest.mark.integration
async def test_04_and_15_and_16_independent_branches_bounded_concurrency_no_dup() -> None:
    max_limit = 2
    active = 0
    peak = 0
    counts: dict[str, int] = {}
    barrier_reached = asyncio.Event()
    release = asyncio.Event()

    async def worker(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal active, peak
        name = inp["id"]
        counts[name] = counts.get(name, 0) + 1
        active += 1
        if active > peak:
            peak = active
        if active == max_limit:
            barrier_reached.set()
        await release.wait()
        active -= 1
        return {"ok": name}

    funcs = FunctionRegistry()
    funcs.register("work.item", worker)

    wf = _wf(
        *[
            _fn_step(f"s{i}", "work.item", inputs={"id": f"s{i}"}, outputs=("ok",))
            for i in range(6)
        ],
        max_concurrency=max_limit,
    )

    engine = ExecutionEngine(
        function_registry=funcs, max_concurrency=max_limit, security_policy=_TEST_ALLOW_ALL
    )
    run_task = asyncio.create_task(engine.run(wf))

    # Wait until exactly max_limit tasks are concurrently inside worker.
    await asyncio.wait_for(barrier_reached.wait(), timeout=2.0)
    await asyncio.sleep(0.02)
    assert active == max_limit
    release.set()

    result = await run_task
    assert result.status is RunStatus.SUCCEEDED
    assert peak == max_limit
    assert result.max_observed_concurrency == max_limit
    assert all(count == 1 for count in counts.values())
    assert set(counts.keys()) == {f"s{i}" for i in range(6)}
    _assert_events_well_formed(result)


@pytest.mark.integration
async def test_06_missing_required_output_fails_downstream() -> None:
    funcs = FunctionRegistry()
    funcs.register("p.bad", lambda _inp: {"other": 1})
    funcs.register("c.ok", lambda inp: {"got": inp["v"]})

    wf = _wf(
        _fn_step("producer", "p.bad", outputs=("expected",)),
        _fn_step(
            "consumer",
            "c.ok",
            depends_on=(StepDependency(step_id="producer", required_output="expected"),),
            input_refs={"v": OutputRef(step_id="producer", output_key="expected")},
            outputs=("got",),
        ),
    )

    result = await ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL).run(wf)
    assert result.status is RunStatus.FAILED
    assert result.step_statuses["producer"] is StepStatus.SUCCEEDED
    assert result.step_statuses["consumer"] is StepStatus.FAILED
    assert any(e.code == "MISSING_REQUIRED_OUTPUT" for e in result.errors)
    _assert_events_well_formed(result)


@pytest.mark.integration
async def test_07_invalid_output_schema_fails_step() -> None:
    class OutModel(BaseModel):
        count: int

    funcs = FunctionRegistry()
    funcs.register("s.bad_out", lambda _inp: {"count": "not-an-int"}, output_model=OutModel)

    wf = _wf(_fn_step("s1", "s.bad_out", outputs=("count",)))
    result = await ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL).run(wf)

    assert result.status is RunStatus.FAILED
    assert result.step_statuses["s1"] is StepStatus.FAILED
    assert result.errors[0].code == "INVALID_OUTPUT_SCHEMA"
    _assert_events_well_formed(result)


@pytest.mark.unit
async def test_08_and_09_registry_unknown_and_duplicate() -> None:
    funcs = FunctionRegistry()
    funcs.register("fn.a", lambda _inp: {})
    with pytest.raises(HandlerExecutionError) as exc_dup:
        funcs.register("fn.a", lambda _inp: {})
    assert exc_dup.value.code == "DUPLICATE_HANDLER"

    tools = ToolRegistry()
    tools.register("t.a", lambda _inp: {}, side_effect=SideEffectCategory.READ_ONLY)
    with pytest.raises(HandlerExecutionError) as exc_tdup:
        tools.register("t.a", lambda _inp: {})
    assert exc_tdup.value.code == "DUPLICATE_TOOL"

    engine = ExecutionEngine(
        function_registry=funcs, tool_registry=tools, security_policy=_TEST_ALLOW_ALL
    )
    wf = _wf(_fn_step("s1", "fn.missing"))
    with pytest.raises(WorkflowValidationError) as exc_missing:
        await engine.run(wf)
    assert exc_missing.value.code == "UNKNOWN_HANDLER"


@pytest.mark.integration
async def test_10_11_12_13_14_failure_propagation_preserves_independent_branch() -> None:
    funcs = FunctionRegistry()

    def boom(_inp: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("intentional failure")

    funcs.register("ok", lambda inp: {"val": inp["x"]})
    funcs.register("boom", boom)

    wf = _wf(
        _fn_step("fail_root", "boom", outputs=("out",)),
        _fn_step(
            "blocked_child",
            "ok",
            depends_on=(StepDependency(step_id="fail_root"),),
            inputs={"x": 1},
        ),
        _fn_step(
            "blocked_grandchild",
            "ok",
            depends_on=(StepDependency(step_id="blocked_child"),),
            inputs={"x": 2},
        ),
        _fn_step("independent_ok", "ok", inputs={"x": 99}, outputs=("val",)),
    )

    result = await ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL).run(wf)
    assert result.status is RunStatus.FAILED
    assert result.step_statuses["fail_root"] is StepStatus.FAILED
    assert result.step_statuses["blocked_child"] is StepStatus.SKIPPED
    assert result.step_statuses["blocked_grandchild"] is StepStatus.SKIPPED
    assert result.step_statuses["independent_ok"] is StepStatus.SUCCEEDED
    assert result.outputs["independent_ok"]["val"] == 99
    assert "fail_root" in result.skipped_reasons["blocked_child"]
    assert "blocked_child" in result.skipped_reasons["blocked_grandchild"]
    _assert_events_well_formed(result)


@pytest.mark.integration
async def test_17_18_async_and_blocking_sync_do_not_block_event_loop() -> None:
    sync_started = threading.Event()
    async_finished = asyncio.Event()

    def blocking_sync(_inp: dict[str, Any]) -> dict[str, Any]:
        sync_started.set()
        # Wait in thread while event loop must keep advancing async tasks.
        time.sleep(0.1)
        return {"thread_ok": True}

    async def fast_async(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.01)
        async_finished.set()
        return {"async_ok": True}

    funcs = FunctionRegistry()
    funcs.register("sync.block", blocking_sync)
    funcs.register("async.fast", fast_async)

    wf = _wf(
        _fn_step("sync_s", "sync.block", outputs=("thread_ok",)),
        _fn_step("async_s", "async.fast", outputs=("async_ok",)),
        max_concurrency=2,
    )

    loop_ticks = 0

    async def ticker() -> None:
        nonlocal loop_ticks
        while not async_finished.is_set():
            loop_ticks += 1
            await asyncio.sleep(0.005)

    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)
    run_res, _ = await asyncio.gather(engine.run(wf), ticker())

    assert run_res.status is RunStatus.SUCCEEDED
    assert sync_started.is_set()
    assert async_finished.is_set()
    assert loop_ticks >= 1
    assert run_res.outputs["sync_s"]["thread_ok"] is True
    assert run_res.outputs["async_s"]["async_ok"] is True


@pytest.mark.integration
async def test_23_sequential_and_parallel_produce_equivalent_results() -> None:
    funcs = FunctionRegistry()
    funcs.register("calc.item", lambda inp: {"sq": inp["n"] * inp["n"]})
    funcs.register(
        "calc.sum",
        lambda inp: {"total": inp["a"] + inp["b"] + inp["c"]},
    )

    def make_wf(conc: int) -> WorkflowDefinition:
        return _wf(
            _fn_step("s1", "calc.item", inputs={"n": 2}, outputs=("sq",)),
            _fn_step("s2", "calc.item", inputs={"n": 3}, outputs=("sq",)),
            _fn_step("s3", "calc.item", inputs={"n": 4}, outputs=("sq",)),
            _fn_step(
                "total",
                "calc.sum",
                depends_on=(
                    StepDependency(step_id="s1"),
                    StepDependency(step_id="s2"),
                    StepDependency(step_id="s3"),
                ),
                input_refs={
                    "a": OutputRef(step_id="s1", output_key="sq"),
                    "b": OutputRef(step_id="s2", output_key="sq"),
                    "c": OutputRef(step_id="s3", output_key="sq"),
                },
                outputs=("total",),
            ),
            max_concurrency=conc,
        )

    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)
    seq = await engine.run(make_wf(1))
    par = await engine.run(make_wf(4))

    assert seq.status is RunStatus.SUCCEEDED
    assert par.status is RunStatus.SUCCEEDED
    assert seq.max_observed_concurrency == 1
    assert dict(seq.outputs) == dict(par.outputs)
    assert seq.outputs["total"]["total"] == 29


@pytest.mark.integration
async def test_24_repeated_engine_runs_do_not_leak_state() -> None:
    funcs = FunctionRegistry()
    funcs.register("echo", lambda inp: {"v": inp["v"]})
    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)

    r1 = await engine.run(_wf(_fn_step("s1", "echo", outputs=("v",))), inputs={"v": "first"})
    r2 = await engine.run(_wf(_fn_step("s1", "echo", outputs=("v",))), inputs={"v": "second"})

    assert r1.run_id != r2.run_id
    assert r1.outputs["s1"]["v"] == "first"
    assert r2.outputs["s1"]["v"] == "second"
    assert all(e.run_id == r1.run_id for e in r1.events)
    assert all(e.run_id == r2.run_id for e in r2.events)


@pytest.mark.unit
async def test_25_unsupported_agent_node_rejected_before_execution() -> None:
    """Agent steps referencing an unregistered provider are rejected before execution."""
    engine = ExecutionEngine(security_policy=_TEST_ALLOW_ALL)
    wf = _wf(StepDefinition(id="agent_1", type=StepType.AGENT, provider="mock"))
    with pytest.raises(WorkflowValidationError) as exc_info:
        await engine.run(wf)
    assert exc_info.value.code == "UNKNOWN_PROVIDER"


@pytest.mark.integration
async def test_26_controlled_shutdown_cancels_cleanly() -> None:
    started = asyncio.Event()
    never = asyncio.Event()

    async def stall(_inp: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await never.wait()
        return {"done": True}

    funcs = FunctionRegistry()
    funcs.register("stall", stall)

    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)
    task = asyncio.create_task(engine.run(_wf(_fn_step("slow", "stall", outputs=("done",)))))
    await asyncio.wait_for(started.wait(), timeout=2.0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Engine must cleanly release its active lock after cancellation.
    funcs.register("quick", lambda _inp: {"ok": True})
    follow_up = await engine.run(_wf(_fn_step("q", "quick", outputs=("ok",))))
    assert follow_up.status is RunStatus.SUCCEEDED


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_value",
    [float("nan"), float("inf"), float("-inf"), object()],
)
async def test_non_json_or_non_finite_output_rejected_as_structured_failure(
    bad_value: Any,
) -> None:
    funcs = FunctionRegistry()
    funcs.register("bad_out", lambda _inp: {"value": bad_value})

    engine = ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL)
    result = await engine.run(_wf(_fn_step("s1", "bad_out", outputs=("value",))))
    assert result.status is RunStatus.FAILED
    assert result.step_statuses["s1"] is StepStatus.FAILED
    assert "s1" not in result.outputs
    assert result.errors[0].code == "INVALID_OUTPUT_TYPE"
