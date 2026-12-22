"""Stage 4 crash recovery and resumable execution tests (C01-C14 matrix).

Uses isolated temporary SQLite databases, dedicated child subprocesses, explicit
synchronization signal files, and an independent external side-effect fixture
store (never touching production systems or development databases).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agentruntime.core.context import InMemoryRunContext
from agentruntime.core.engine import ExecutionEngine
from agentruntime.core.reconstruction import reconstruct_run_context
from agentruntime.exceptions import (
    CheckpointIntegrityError,
    DatabaseOwnershipError,
    HandlerCompatibilityError,
    RecoveryError,
)
from agentruntime.models.events import EventType
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    OutputRef,
    RetryPolicy,
    RuntimeConfig,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.reliability import (
    ReconciliationResult,
    ReconciliationStatus,
    build_handler_manifest,
)
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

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
    input_refs: dict[str, OutputRef] | None = None,
    outputs: tuple[str, ...] = (),
) -> StepDefinition:
    return StepDefinition(
        id=step_id,
        type=StepType.FUNCTION,
        function=function,
        depends_on=depends_on,
        input_refs=input_refs or {},
        outputs=outputs,
        retry_policy=RetryPolicy(max_attempts=3),
    )


def _tool_step(
    step_id: str,
    tool: str,
    *,
    depends_on: tuple[StepDependency, ...] = (),
    input_refs: dict[str, OutputRef] | None = None,
    outputs: tuple[str, ...] = (),
) -> StepDefinition:
    return StepDefinition(
        id=step_id,
        type=StepType.TOOL,
        tool=tool,
        depends_on=depends_on,
        input_refs=input_refs or {},
        outputs=outputs,
    )


def _wait_for_file(path: Path, *, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                return content
        time.sleep(0.02)
    raise TimeoutError(f"Timed out waiting for signal file: {path}")


def _spawn_and_kill_at_signal(
    script: str,
    signal_file: Path,
    *,
    timeout: float = 10.0,
) -> str:
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        signal_data = _wait_for_file(signal_file, timeout=timeout)
    except Exception as exc:
        proc.kill()
        out, err = proc.communicate(timeout=5.0)
        raise AssertionError(
            f"Child failed before signaling.\nSTDOUT:\n{out}\nSTDERR:\n{err}"
        ) from exc
    proc.kill()
    proc.wait(timeout=5.0)
    return signal_data


def _linear_workflow() -> WorkflowDefinition:
    return WorkflowDefinition(
        name="recovery-linear",
        version="1.0.0",
        runtime=RuntimeConfig(max_concurrency=2),
        steps=(
            _fn_step("s1", "fn.s1", outputs=("a",)),
            _fn_step(
                "s2",
                "fn.s2",
                depends_on=(StepDependency(step_id="s1", required_output="a"),),
                input_refs={"a": OutputRef(step_id="s1", output_key="a")},
                outputs=("b",),
            ),
            _fn_step(
                "s3",
                "fn.s3",
                depends_on=(StepDependency(step_id="s2", required_output="b"),),
                input_refs={"b": OutputRef(step_id="s2", output_key="b")},
                outputs=("c",),
            ),
        ),
    )


def _make_linear_registry(log_file: Path | None = None) -> FunctionRegistry:
    def _log(name: str) -> None:
        if log_file is not None:
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(f"{name}\n")

    def s1(inp: dict[str, Any]) -> dict[str, Any]:
        _log("s1")
        return {"a": int(inp["seed"]) + 1}

    def s2(inp: dict[str, Any]) -> dict[str, Any]:
        _log("s2")
        return {"b": int(inp["a"]) * 10}

    def s3(inp: dict[str, Any]) -> dict[str, Any]:
        _log("s3")
        return {"c": int(inp["b"]) + 5}

    funcs = FunctionRegistry()
    funcs.register("fn.s1", s1, side_effect=SideEffectCategory.PURE)
    funcs.register("fn.s2", s2, side_effect=SideEffectCategory.PURE)
    funcs.register("fn.s3", s3, side_effect=SideEffectCategory.PURE)
    return funcs


class _FixtureReconciler:
    """Trusted adapter querying an independent external fixture JSONL file."""

    def __init__(self, fixture_path: Path) -> None:
        self._fixture_path = fixture_path

    async def reconcile(
        self,
        *,
        run_id: str,
        step_id: str,
        logical_operation_id: str,
        handler_name: str,
    ) -> ReconciliationResult:
        if not self._fixture_path.exists():
            return ReconciliationResult(
                status=ReconciliationStatus.NOT_APPLIED,
                reason="No external effect found in fixture store.",
            )
        for line in self._fixture_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("logical_operation_id") == logical_operation_id:
                return ReconciliationResult(
                    status=ReconciliationStatus.APPLIED,
                    output={"effect_id": record["effect_id"], "applied": True},
                    reason="Verified in independent external fixture store.",
                )
        return ReconciliationResult(
            status=ReconciliationStatus.NOT_APPLIED,
            reason="No matching logical_operation_id in fixture store.",
        )


@pytest.mark.recovery
async def test_c01_crash_before_run_creation(tmp_path: Path) -> None:
    db_path = tmp_path / "c01.db"
    sig = tmp_path / "c01.sig"
    script = f"""
import asyncio, time
from pathlib import Path
from agentruntime.persistence import SQLiteDatabase

async def main():
    async with SQLiteDatabase({str(db_path)!r}):
        Path({str(sig)!r}).write_text("READY", encoding="utf-8")
        time.sleep(30)

asyncio.run(main())
"""
    _spawn_and_kill_at_signal(script, sig)
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(persistence=SQLitePersistence(db), security_policy=_TEST_ALLOW_ALL)
        assert await engine.list_interrupted_runs() == []
        assert (await db.verify_integrity()).ok is True


@pytest.mark.recovery
async def test_c02_c03_crash_after_run_creation_before_step_claim(tmp_path: Path) -> None:
    db_path = tmp_path / "c02.db"
    wf = _linear_workflow()
    funcs = _make_linear_registry()

    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        wfv = await p.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            initial_inputs={"seed": 4},
            emit_initial_event=False,
        )
        await p.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
            handler_manifest=build_handler_manifest(wf, functions=funcs, tools=ToolRegistry()),
        )
        run_id = ctx.run_id

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        assert run_id in await engine.list_interrupted_runs()
        result = await engine.resume(run_id)
        assert result.status is RunStatus.SUCCEEDED
        assert dict(result.outputs["s3"]) == {"c": 55}


@pytest.mark.recovery
async def test_c04_c05_crash_during_pure_function_real_subprocess(tmp_path: Path) -> None:
    db_path = tmp_path / "c05.db"
    sig = tmp_path / "c05.sig"
    log = tmp_path / "c05.log"
    script = f"""
import asyncio, time
from pathlib import Path
from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    OutputRef,
    RetryPolicy,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry

def _log(name):
    with Path({str(log)!r}).open("a", encoding="utf-8") as fh:
        fh.write(f"{{name}}\\n")

def s1(inp):
    _log("s1")
    return {{"a": int(inp["seed"]) + 1}}

def s2(inp):
    _log("s2_started")
    Path({str(sig)!r}).write_text("IN_S2", encoding="utf-8")
    time.sleep(30)
    return {{"b": int(inp["a"]) * 10}}

def s3(inp):
    _log("s3")
    return {{"c": int(inp["b"]) + 5}}

async def main():
    funcs = FunctionRegistry()
    funcs.register("fn.s1", s1, side_effect=SideEffectCategory.PURE)
    funcs.register("fn.s2", s2, side_effect=SideEffectCategory.PURE)
    funcs.register("fn.s3", s3, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="recovery-linear",
        version="1.0.0",
        steps=(
            StepDefinition(id="s1", type=StepType.FUNCTION, function="fn.s1", outputs=("a",)),
            StepDefinition(
                id="s2",
                type=StepType.FUNCTION,
                function="fn.s2",
                depends_on=(StepDependency(step_id="s1", required_output="a"),),
                input_refs={{"a": OutputRef(step_id="s1", output_key="a")}},
                outputs=("b",),
                retry_policy=RetryPolicy(max_attempts=3),
            ),
            StepDefinition(
                id="s3",
                type=StepType.FUNCTION,
                function="fn.s3",
                depends_on=(StepDependency(step_id="s2", required_output="b"),),
                input_refs={{"b": OutputRef(step_id="s2", output_key="b")}},
                outputs=("c",),
            ),
        ),
    )
    async with SQLiteDatabase({str(db_path)!r}) as db:
        pol = SecurityPolicy(
            policy_id="t",
            version="1.0.0",
            rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),),
        )
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=pol,
        )
        await engine.run(wf, inputs={{"seed": 4}}, run_id="run_c05")

asyncio.run(main())
"""
    _spawn_and_kill_at_signal(script, sig)

    funcs = _make_linear_registry(log)
    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs, persistence=p, security_policy=_TEST_ALLOW_ALL
        )
        report = await engine.recover("run_c05")
        assert report.can_resume is True
        assert report.retained_steps == ("s1",)
        assert report.rescheduled_steps == ("s2",)

        result = await engine.resume("run_c05")
        assert result.status is RunStatus.SUCCEEDED
        assert dict(result.outputs["s3"]) == {"c": 55}

        calls = log.read_text(encoding="utf-8").splitlines()
        # C07: s1 was committed before crash and must NEVER be invoked again.
        assert calls.count("s1") == 1
        assert calls.count("s2") == 1  # recovered pure attempt
        assert calls.count("s3") == 1

        info = await engine.inspect_run("run_c05")
        s2_attempts = [a for a in info.attempts if a.step_id == "s2"]
        assert len(s2_attempts) == 2
        assert s2_attempts[0].logical_operation_id == s2_attempts[1].logical_operation_id
        assert s2_attempts[0].status is StepStatus.CANCELLED
        assert s2_attempts[1].status is StepStatus.SUCCEEDED
        event_types = {e.event_type for e in info.events}
        assert EventType.STEP_RETAINED in event_types
        assert EventType.STEP_RESCHEDULED in event_types
        assert EventType.RECOVERY_COMPLETED in event_types


@pytest.mark.recovery
async def test_c06_c08_parallel_dag_preserves_completed_branch(tmp_path: Path) -> None:
    db_path = tmp_path / "c08.db"
    wf = WorkflowDefinition(
        name="recovery-parallel",
        version="1.0.0",
        runtime=RuntimeConfig(max_concurrency=2),
        steps=(
            _fn_step("root", "fn.root", outputs=("x",)),
            _fn_step(
                "branch_ok",
                "fn.ok",
                depends_on=(StepDependency(step_id="root", required_output="x"),),
                input_refs={"x": OutputRef(step_id="root", output_key="x")},
                outputs=("ok_val",),
            ),
            _fn_step(
                "branch_mid",
                "fn.mid",
                depends_on=(StepDependency(step_id="root", required_output="x"),),
                input_refs={"x": OutputRef(step_id="root", output_key="x")},
                outputs=("mid_val",),
            ),
            _fn_step(
                "join",
                "fn.join",
                depends_on=(
                    StepDependency(step_id="branch_ok"),
                    StepDependency(step_id="branch_mid"),
                ),
                input_refs={
                    "ok_val": OutputRef(step_id="branch_ok", output_key="ok_val"),
                    "mid_val": OutputRef(step_id="branch_mid", output_key="mid_val"),
                },
                outputs=("sum",),
            ),
        ),
    )

    counts = {"root": 0, "ok": 0, "mid": 0, "join": 0}
    funcs = FunctionRegistry()
    funcs.register(
        "fn.root", lambda inp: counts.__setitem__("root", counts["root"] + 1) or {"x": 5}
    )
    funcs.register(
        "fn.ok", lambda inp: counts.__setitem__("ok", counts["ok"] + 1) or {"ok_val": inp["x"] * 2}
    )
    funcs.register(
        "fn.mid",
        lambda inp: counts.__setitem__("mid", counts["mid"] + 1) or {"mid_val": inp["x"] * 3},
    )
    funcs.register(
        "fn.join",
        lambda inp: (
            counts.__setitem__("join", counts["join"] + 1)
            or {"sum": inp["ok_val"] + inp["mid_val"]}
        ),
    )

    # Simulate state right after root and branch_ok committed, while branch_mid crashed mid-run.
    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        wfv = await p.workflows.register(wf)
        ctx = InMemoryRunContext(workflow=wf, workflow_version_id=wfv.id, emit_initial_event=False)
        await p.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
            handler_manifest=build_handler_manifest(wf, functions=funcs, tools=ToolRegistry()),
        )
        await p.transition_run(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            target=RunStatus.RUNNING,
            event_type=EventType.RUN_STARTED,
        )
        await p.mark_step_ready(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="root"
        )
        att_root = ctx.prepare_step_attempt("root")
        await p.start_step_attempt(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="root", attempt=att_root
        )
        await p.complete_step_succeeded(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="root",
            attempt=att_root,
            output={"x": 5},
        )
        await p.mark_step_ready(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="branch_ok"
        )
        att_ok = ctx.prepare_step_attempt("branch_ok")
        await p.start_step_attempt(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="branch_ok",
            attempt=att_ok,
        )
        await p.complete_step_succeeded(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="branch_ok",
            attempt=att_ok,
            output={"ok_val": 10},
        )
        await p.mark_step_ready(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="branch_mid"
        )
        att_mid = ctx.prepare_step_attempt("branch_mid")
        await p.start_step_attempt(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="branch_mid",
            attempt=att_mid,
        )
        run_id = ctx.run_id

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        result = await engine.resume(run_id)
        assert result.status is RunStatus.SUCCEEDED
        assert dict(result.outputs["join"]) == {"sum": 25}
        assert counts == {"root": 0, "ok": 0, "mid": 1, "join": 1}


@pytest.mark.recovery
async def test_c09_external_side_effect_reconciled_and_non_idempotent_blocked(
    tmp_path: Path,
) -> None:
    fixture = tmp_path / "external_effects.jsonl"
    db_rec = tmp_path / "c09_reconcile.db"
    db_block = tmp_path / "c09_block.db"

    wf = WorkflowDefinition(
        name="external-effect-wf",
        version="1.0.0",
        steps=(_tool_step("charge", "ext.charge", outputs=("effect_id", "applied")),),
    )

    def apply_external(inp: dict[str, Any]) -> dict[str, Any]:
        # Records effect in independent fixture store outside SQLite transaction.
        op_id = str(inp.get("op_id", "op_default"))
        rec = {"logical_operation_id": op_id, "effect_id": f"eff_{op_id}"}
        with fixture.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        return {"effect_id": rec["effect_id"], "applied": True}

    # Case A: RECONCILABLE tool with fixture reconciler -> zero duplicate external effects!
    tools_rec = ToolRegistry()
    tools_rec.register("ext.charge", apply_external, side_effect=SideEffectCategory.RECONCILABLE)

    async with SQLiteDatabase(db_rec) as db:
        p = SQLitePersistence(db)
        wfv = await p.workflows.register(wf)
        ctx = InMemoryRunContext(workflow=wf, workflow_version_id=wfv.id, emit_initial_event=False)
        await p.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
            handler_manifest=build_handler_manifest(
                wf, functions=FunctionRegistry(), tools=tools_rec
            ),
        )
        await p.transition_run(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            target=RunStatus.RUNNING,
            event_type=EventType.RUN_STARTED,
        )
        await p.mark_step_ready(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="charge"
        )
        att = ctx.prepare_step_attempt("charge")
        await p.start_step_attempt(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="charge", attempt=att
        )
        # External effect succeeded BEFORE runtime committed step output!
        apply_external({"op_id": att.logical_operation_id})
        run_id_rec = ctx.run_id

    async with SQLiteDatabase(db_rec) as db:
        engine = ExecutionEngine(
            tool_registry=tools_rec,
            persistence=SQLitePersistence(db),
            reconcilers={"ext.charge": _FixtureReconciler(fixture)},
            security_policy=_TEST_ALLOW_ALL,
        )
        report = await engine.recover(run_id_rec)
        assert report.reconciled_steps == ("charge",)
        assert report.blocked_unknown_steps == ()
        result = await engine.resume(run_id_rec)
        assert result.status is RunStatus.SUCCEEDED
        # Verify fixture store contains EXACTLY 1 effect (no duplicate!).
        effects = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()]
        assert len(effects) == 1

    # Case B: NON_IDEMPOTENT tool -> MUST stop in UNKNOWN_OUTCOME / WAITING_RECONCILIATION!
    tools_unsafe = ToolRegistry()
    tools_unsafe.register(
        "ext.charge", apply_external, side_effect=SideEffectCategory.NON_IDEMPOTENT
    )

    async with SQLiteDatabase(db_block) as db:
        p = SQLitePersistence(db)
        wfv = await p.workflows.register(wf)
        ctx = InMemoryRunContext(workflow=wf, workflow_version_id=wfv.id, emit_initial_event=False)
        await p.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
            handler_manifest=build_handler_manifest(
                wf, functions=FunctionRegistry(), tools=tools_unsafe
            ),
        )
        await p.transition_run(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            target=RunStatus.RUNNING,
            event_type=EventType.RUN_STARTED,
        )
        await p.mark_step_ready(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="charge"
        )
        att = ctx.prepare_step_attempt("charge")
        await p.start_step_attempt(
            run_id=ctx.run_id, correlation_id=ctx.correlation_id, step_id="charge", attempt=att
        )
        run_id_block = ctx.run_id

    async with SQLiteDatabase(db_block) as db:
        engine = ExecutionEngine(
            tool_registry=tools_unsafe,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        report = await engine.recover(run_id_block)
        assert report.can_resume is False
        assert report.blocked_unknown_steps == ("charge",)
        assert report.resulting_status is RunStatus.WAITING_RECONCILIATION
        with pytest.raises(RecoveryError, match="cannot be safely resumed"):
            await engine.resume(run_id_block)


@pytest.mark.recovery
async def test_c10_c11_c12_c13_c14_transaction_terminal_and_double_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "c10_14.db"
    wf = _linear_workflow()
    funcs = _make_linear_registry()

    # C10: injected failure between state update and event insert leaves no partial success.
    def fail_on_complete(evt: EventType) -> None:
        if evt is EventType.STEP_COMPLETED:
            raise RuntimeError("boom between state and event")

    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db, _before_event_hook=fail_on_complete)
        engine = ExecutionEngine(
            function_registry=funcs, persistence=p, security_policy=_TEST_ALLOW_ALL
        )
        with pytest.raises(RuntimeError, match="boom between state and event"):
            await engine.run(wf, inputs={"seed": 1}, run_id="run_c10")

    # C11 & C14: fresh connection observes authoritative DB state and supports repeated recover().
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        r1 = await engine.recover("run_c10")
        r2 = await engine.recover("run_c10")
        assert r1.can_resume is True
        assert r2.can_resume is True
        final = await engine.resume("run_c10")
        assert final.status is RunStatus.SUCCEEDED
        assert dict(final.outputs["s3"]) == {"c": 25}

        # C13: terminal run cannot be resumed again.
        with pytest.raises(RecoveryError, match="terminal"):
            await engine.resume("run_c10")


@pytest.mark.recovery
async def test_handler_manifest_mismatch_and_missing_handler_block_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "manifest.db"
    wf = _linear_workflow()
    funcs_v1 = _make_linear_registry()

    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        wfv = await p.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            initial_inputs={"seed": 1},
            emit_initial_event=False,
        )
        await p.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
            handler_manifest=build_handler_manifest(wf, functions=funcs_v1, tools=ToolRegistry()),
        )
        run_id = ctx.run_id

    # Missing handler blocks recovery.
    empty_funcs = FunctionRegistry()
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=empty_funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        with pytest.raises(HandlerCompatibilityError):
            await engine.recover(run_id)

    # Changed handler version blocks recovery.
    funcs_v2 = FunctionRegistry()
    funcs_v2.register("fn.s1", lambda inp: {"a": 1}, version="2.0.0")
    funcs_v2.register("fn.s2", lambda inp: {"b": 2})
    funcs_v2.register("fn.s3", lambda inp: {"c": 3})
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs_v2,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        with pytest.raises(HandlerCompatibilityError):
            await engine.recover(run_id)


@pytest.mark.recovery
async def test_corrupted_checkpoint_and_competing_recovery_lock(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt_cp.db"
    wf = _linear_workflow()
    funcs = _make_linear_registry()

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        res = await engine.run(wf, inputs={"seed": 1}, run_id="run_cp")
        cp = await engine.persistence.checkpoints.get_latest(res.run_id)  # type: ignore[union-attr]
        assert cp is not None
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE checkpoints SET state_snapshot_json = ? WHERE checkpoint_id = ?",
                ('{"tampered":true}', cp.checkpoint_id),
            )

    async with SQLiteDatabase(db_path) as db:
        with pytest.raises(CheckpointIntegrityError):
            await reconstruct_run_context(SQLitePersistence(db), "run_cp")

        # Competing recovery executor is rejected by OS lock.
        db_other = SQLiteDatabase(db_path)
        with pytest.raises(DatabaseOwnershipError):
            await db_other.open()
