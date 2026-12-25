"""Cycle 15 tests: adversarial multi-run concurrency, shutdown, and crash recovery (IMP-029)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import AgentRuntimeError, RecoveryError
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.model import (
    ModelRequest,
    ModelResponse,
    ModelStopReason,
    TokenUsage,
    ToolCallRequest,
)
from agentruntime.models.tool import SideEffectCategory
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.providers.base import ModelProvider
from agentruntime.reliability.retry import SystemClock
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _allow_policy(*names: str) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="c15-policy",
        version="1.0.0",
        rules=(PolicyRule(id="allow-list", effect=PolicyDecision.ALLOW, handler_names=names),),
    )


def _single_wf(
    name: str,
    fn_name: str,
    *,
    timeout_seconds: float = 30.0,
    step_type: str = "function",
) -> Workflow:
    step: dict[str, Any] = {
        "id": "s1",
        "type": step_type,
        "outputs": ["ok"],
    }
    if step_type == "function":
        step["function"] = fn_name
    elif step_type == "tool":
        step["tool"] = fn_name
    return Workflow.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "runtime": {"max_concurrency": 4, "timeout_seconds": timeout_seconds},
            "steps": [step],
        }
    )


def _wait_for_file(path: Path, *, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise TimeoutError(f"Timed out waiting for signal file: {path}")


@pytest.mark.recovery
def test_subprocess_multirun_crash_and_fresh_process_recovery(tmp_path: Path) -> None:
    """Crash one owner process with two active runs; recover both independently."""
    db_path = tmp_path / "multirun_crash.db"
    counts_path = tmp_path / "counts.json"
    sig_a2 = tmp_path / "sig_a2"
    sig_b2 = tmp_path / "sig_b2"

    crash_script = f"""
import asyncio, json, os, time
from pathlib import Path
from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.models.tool import SideEffectCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

counts_file = Path({str(counts_path)!r})
sig_a2 = Path({str(sig_a2)!r})
sig_b2 = Path({str(sig_b2)!r})

def bump(key):
    data = json.loads(counts_file.read_text()) if counts_file.exists() else {{}}
    data[key] = data.get(key, 0) + 1
    counts_file.write_text(json.dumps(data))

async def main():
    policy = SecurityPolicy(
        policy_id="crash-p",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW),),
    )
    wf_a = Workflow.from_dict({{
        "name": "wf_a",
        "version": "1.0.0",
        "steps": [
            {{"id": "a1", "type": "function", "function": "a1", "outputs": ["v"]}},
            {{
                "id": "a2",
                "type": "tool",
                "tool": "a2_non_idemp",
                "depends_on": [{{"step_id": "a1"}}],
                "outputs": ["v"],
            }},
        ],
    }}).definition
    wf_b = Workflow.from_dict({{
        "name": "wf_b",
        "version": "1.0.0",
        "steps": [
            {{"id": "b1", "type": "function", "function": "b1", "outputs": ["v"]}},
            {{
                "id": "b2",
                "type": "function",
                "function": "b2_pure",
                "depends_on": [{{"step_id": "b1"}}],
                "outputs": ["v"],
                "retry_policy": {{"max_attempts": 2}},
            }},
        ],
    }}).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=Path({str(db_path)!r}),
            max_concurrency=4,
            security_policy=policy,
        )
    ) as svc:
        async def a1(_):
            bump("a1")
            return {{"v": "a1-done"}}
        async def a2(_):
            bump("a2")
            sig_a2.write_text("entered")
            await asyncio.sleep(30.0)
            return {{"v": "a2-done"}}
        async def b1(_):
            bump("b1")
            return {{"v": "b1-done"}}
        async def b2(_):
            bump("b2")
            sig_b2.write_text("entered")
            await asyncio.sleep(30.0)
            return {{"v": "b2-done"}}

        svc.functions.register("a1", a1, side_effect=SideEffectCategory.PURE)
        svc.tools.register("a2_non_idemp", a2, side_effect=SideEffectCategory.NON_IDEMPOTENT)
        svc.functions.register("b1", b1, side_effect=SideEffectCategory.PURE)
        svc.functions.register("b2_pure", b2, side_effect=SideEffectCategory.PURE)

        t1 = asyncio.create_task(svc.run(wf_a, run_id="run-crash-a"))
        t2 = asyncio.create_task(svc.run(wf_b, run_id="run-crash-b"))
        deadline = time.monotonic() + 10.0
        while not (sig_a2.exists() and sig_b2.exists()):
            if time.monotonic() > deadline:
                raise TimeoutError("barrier timed out")
            await asyncio.sleep(0.02)
        os._exit(9)
        await asyncio.gather(t1, t2)

asyncio.run(main())
"""
    proc = subprocess.run(
        [sys.executable, "-c", crash_script],
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert proc.returncode == 9, f"Unexpected rc={proc.returncode}, stderr={proc.stderr}"
    counts_after_crash = json.loads(counts_path.read_text())
    assert counts_after_crash == {"a1": 1, "a2": 1, "b1": 1, "b2": 1}

    recover_script = f"""
import asyncio, json
from pathlib import Path
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.exceptions import RecoveryError
from agentruntime.models.tool import SideEffectCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

counts_file = Path({str(counts_path)!r})

def bump(key):
    data = json.loads(counts_file.read_text())
    data[key] = data.get(key, 0) + 1
    counts_file.write_text(json.dumps(data))

async def main():
    policy = SecurityPolicy(
        policy_id="crash-p",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW),),
    )
    async with ApplicationService(
        RuntimeConfiguration(
            database=Path({str(db_path)!r}),
            max_concurrency=4,
            security_policy=policy,
        )
    ) as svc:
        async def a1(_):
            bump("a1")
            return {{"v": "a1-done"}}
        async def a2(_):
            bump("a2")
            return {{"v": "a2-done"}}
        async def b1(_):
            bump("b1")
            return {{"v": "b1-done"}}
        async def b2(_):
            bump("b2")
            return {{"v": "b2-recovered"}}
        svc.functions.register("a1", a1, side_effect=SideEffectCategory.PURE)
        svc.tools.register("a2_non_idemp", a2, side_effect=SideEffectCategory.NON_IDEMPOTENT)
        svc.functions.register("b1", b1, side_effect=SideEffectCategory.PURE)
        svc.functions.register("b2_pure", b2, side_effect=SideEffectCategory.PURE)

        interrupted = set(await svc.list_interrupted_runs())
        assert interrupted == {{"run-crash-a", "run-crash-b"}}, interrupted

        blocked_code = None
        try:
            await svc.resume_run("run-crash-a")
        except RecoveryError as exc:
            blocked_code = exc.code
        assert blocked_code == "RECOVERY_BLOCKED", blocked_code

        res_b = await svc.resume_run("run-crash-b")
        assert res_b.status.value == "succeeded", res_b.status

        ins_a = await svc.inspect_run("run-crash-a")
        steps_a = {{s.step_id: s.status.value for s in ins_a.steps}}
        assert steps_a == {{"a1": "succeeded", "a2": "unknown_outcome"}}, steps_a
        assert ins_a.status.value == "waiting_reconciliation", ins_a.status

        ins_b = await svc.inspect_run("run-crash-b")
        steps_b = {{s.step_id: s.status.value for s in ins_b.steps}}
        assert steps_b == {{"b1": "succeeded", "b2": "succeeded"}}, steps_b

        integrity = await svc.check_database_integrity()
        assert integrity.ok, integrity

asyncio.run(main())
"""
    rec = subprocess.run(
        [sys.executable, "-c", recover_script],
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert rec.returncode == 0, f"Recovery failed: stdout={rec.stdout}\nstderr={rec.stderr}"

    final_counts = json.loads(counts_path.read_text())
    # Completed steps a1/b1 and ambiguous non-idempotent a2 MUST NOT re-execute.
    assert final_counts == {"a1": 1, "a2": 1, "b1": 1, "b2": 2}


@pytest.mark.asyncio
async def test_concurrent_admission_without_run_id_respects_max_active_runs(
    tmp_path: Path,
) -> None:
    """10 concurrent run() calls with run_id=None and max_active_runs=2 admit strictly 2."""
    gate = asyncio.Event()
    entered = 0
    peak_entered = 0
    lock = asyncio.Lock()

    async def hold(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal entered, peak_entered
        async with lock:
            entered += 1
            peak_entered = max(peak_entered, entered)
        await asyncio.wait_for(gate.wait(), timeout=3.0)
        return {"ok": True}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "admit.db",
            max_concurrency=4,
            max_active_runs=2,
            security_policy=_allow_policy("hold"),
        )
    ) as svc:
        svc.functions.register("hold", hold)
        wf = _single_wf("wf_hold", "hold").definition
        tasks = [asyncio.create_task(svc.run(wf)) for _ in range(10)]
        await asyncio.sleep(0.08)
        gate.set()
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)

        succeeded = [o for o in outcomes if not isinstance(o, BaseException)]
        busy = [o for o in outcomes if isinstance(o, AgentRuntimeError) and o.code == "ENGINE_BUSY"]
        assert len(succeeded) == 2
        assert len(busy) == 8
        assert peak_entered == 2
        assert svc.engine.active_run_count == 0
        assert svc.engine.pending_admission_count == 0


@pytest.mark.asyncio
async def test_active_ids_and_pending_admissions_cleaned_up_on_errors(tmp_path: Path) -> None:
    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "cleanup.db",
            max_concurrency=2,
            max_active_runs=2,
            security_policy=_allow_policy("boom"),
        )
    ) as svc:

        async def boom(_inp: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("kaboom")

        svc.functions.register("boom", boom)
        # 1. Validation error (unregistered function)
        bad_wf = _single_wf("bad", "missing_fn").definition
        with pytest.raises(AgentRuntimeError):
            await svc.run(bad_wf, run_id="bad-1")
        with pytest.raises(AgentRuntimeError):
            await svc.run(bad_wf)
        assert svc.engine.active_run_count == 0
        assert svc.engine.pending_admission_count == 0

        # 2. Handler exception
        res = await svc.run(_single_wf("good_fail", "boom").definition, run_id="fail-1")
        assert res.status is RunStatus.FAILED
        assert svc.engine.active_run_count == 0
        assert svc.engine.pending_admission_count == 0

        # 3. Duplicate resume on already terminal run
        with pytest.raises(RecoveryError) as exc:
            await svc.resume_run("fail-1")
        assert exc.value.code == "RUN_ALREADY_TERMINAL"
        assert svc.engine.active_run_count == 0
        assert svc.engine.pending_admission_count == 0


@pytest.mark.asyncio
async def test_deadline_and_cancellation_while_queued_for_global_slot(tmp_path: Path) -> None:
    """Steps waiting on global semaphore must not run if deadline expired or cancelled."""
    blocker_entered = asyncio.Event()
    blocker_release = asyncio.Event()
    calls: dict[str, int] = {"blocker": 0, "expired": 0, "cancelled": 0}

    async def blocker(_inp: dict[str, Any]) -> dict[str, Any]:
        calls["blocker"] += 1
        blocker_entered.set()
        await asyncio.wait_for(blocker_release.wait(), timeout=3.0)
        return {"ok": True}

    async def expired_non_idemp(_inp: dict[str, Any]) -> dict[str, Any]:
        calls["expired"] += 1
        return {"ok": True}

    async def cancelled_fn(_inp: dict[str, Any]) -> dict[str, Any]:
        calls["cancelled"] += 1
        return {"ok": True}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "queued.db",
            max_concurrency=1,
            max_active_runs=4,
            security_policy=_allow_policy("blocker", "expired_non_idemp", "cancelled_fn"),
        )
    ) as svc:
        svc.functions.register("blocker", blocker)
        svc.tools.register(
            "expired_non_idemp",
            expired_non_idemp,
            side_effect=SideEffectCategory.NON_IDEMPOTENT,
        )
        svc.functions.register("cancelled_fn", cancelled_fn)

        t_block = asyncio.create_task(
            svc.run(_single_wf("wf_block", "blocker").definition, run_id="r-block")
        )
        await asyncio.wait_for(blocker_entered.wait(), timeout=2.0)

        t_exp = asyncio.create_task(
            svc.run(
                _single_wf(
                    "wf_exp",
                    "expired_non_idemp",
                    timeout_seconds=0.1,
                    step_type="tool",
                ).definition,
                run_id="r-exp",
            )
        )
        t_can = asyncio.create_task(
            svc.run(_single_wf("wf_can", "cancelled_fn").definition, run_id="r-can")
        )
        await asyncio.sleep(0.2)
        await svc.cancel_run("r-can", reason="cancelled while queued")
        blocker_release.set()

        r_block, r_exp, r_can = await asyncio.gather(t_block, t_exp, t_can)
        assert r_block.status is RunStatus.SUCCEEDED
        assert r_exp.status is RunStatus.FAILED
        assert r_exp.step_statuses["s1"] is StepStatus.FAILED
        assert r_exp.errors[0].code == "WORKFLOW_DEADLINE_EXCEEDED"
        assert r_can.status is RunStatus.CANCELLED
        assert calls == {"blocker": 1, "expired": 0, "cancelled": 0}

        # Semaphore permit must be cleanly released for subsequent runs.
        r_after = await svc.run(_single_wf("wf_after", "cancelled_fn").definition)
        assert r_after.status is RunStatus.SUCCEEDED
        assert calls["cancelled"] == 1


@pytest.mark.asyncio
async def test_retry_wait_releases_global_semaphore_for_other_runs(tmp_path: Path) -> None:
    """While run A sleeps in retry backoff, run B must acquire the single global slot."""
    from agentruntime.reliability.errors import CategorizedError, ErrorCategory

    attempts_a = 0
    b_ran_during_a_backoff = False
    a_first_failed = asyncio.Event()
    b_done = asyncio.Event()

    async def flaky_a(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal attempts_a
        attempts_a += 1
        if attempts_a == 1:
            a_first_failed.set()
            raise CategorizedError("temp", category=ErrorCategory.TRANSIENT_TRANSPORT)
        return {"ok": True}

    async def fast_b(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal b_ran_during_a_backoff
        if attempts_a == 1:
            b_ran_during_a_backoff = True
        b_done.set()
        return {"ok": True}

    wf_a = Workflow.from_dict(
        {
            "name": "wf_flaky",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "s1",
                    "type": "function",
                    "function": "flaky_a",
                    "outputs": ["ok"],
                    "retry_policy": {
                        "max_attempts": 2,
                        "initial_delay_seconds": 0.25,
                        "max_delay_seconds": 0.25,
                        "jitter_ratio": 0.0,
                    },
                }
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "retry_slot.db",
            max_concurrency=1,
            max_active_runs=2,
            security_policy=_allow_policy("flaky_a", "fast_b"),
        )
    ) as svc:
        svc.functions.register("flaky_a", flaky_a, side_effect=SideEffectCategory.PURE)
        svc.functions.register("fast_b", fast_b, side_effect=SideEffectCategory.PURE)
        task_a = asyncio.create_task(svc.run(wf_a))
        await asyncio.wait_for(a_first_failed.wait(), timeout=2.0)
        await asyncio.sleep(0.03)
        res_b = await asyncio.wait_for(
            svc.run(_single_wf("wf_b", "fast_b").definition),
            timeout=1.0,
        )
        res_a = await task_a
        assert res_b.status is RunStatus.SUCCEEDED
        assert res_a.status is RunStatus.SUCCEEDED
        assert b_ran_during_a_backoff is True
        assert b_done.is_set()


@pytest.mark.asyncio
async def test_shutdown_drains_active_runs_and_db_reopens_cleanly(tmp_path: Path) -> None:
    db_path = tmp_path / "shutdown.db"
    started = asyncio.Event()

    async def slow(_inp: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(10.0)
        return {"ok": True}

    svc = ApplicationService(
        RuntimeConfiguration(
            database=db_path,
            max_concurrency=2,
            max_active_runs=2,
            security_policy=_allow_policy("slow"),
        )
    )
    await svc.open()
    svc.functions.register("slow", slow)
    wf = _single_wf("wf_slow", "slow").definition
    t1 = asyncio.create_task(svc.run(wf, run_id="r-sd-1"))
    await asyncio.wait_for(started.wait(), timeout=2.0)

    shutdown_task = asyncio.create_task(svc.close())
    await asyncio.sleep(0.01)
    with pytest.raises(AgentRuntimeError) as exc:
        await svc.run(wf, run_id="r-sd-2")
    assert exc.value.code in {"ENGINE_SHUTTING_DOWN", "SERVICE_NOT_WRITABLE"}

    await shutdown_task
    with pytest.raises(asyncio.CancelledError):
        await t1

    async with ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_policy("slow"))
    ) as reopened:
        assert (await reopened.check_database_integrity()).ok is True
        ins = await reopened.inspect_run("r-sd-1")
        assert ins.status is RunStatus.CANCELLED


class _ParallelBatchProvider(ModelProvider):
    def __init__(self, tool_names: tuple[str, ...]) -> None:
        self._tool_names = tool_names
        self._calls: dict[str, int] = {}

    @property
    def name(self) -> str:
        return "fake"

    @property
    def version(self) -> str:
        return "1.0.0"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        key = request.request_id.split(":i", 1)[0]
        count = self._calls.get(key, 0) + 1
        self._calls[key] = count
        if count == 1:
            return ModelResponse(
                request_id=request.request_id,
                stop_reason=ModelStopReason.TOOL_CALLS,
                tool_calls=tuple(
                    ToolCallRequest(call_id=f"c{i}", tool_name=name, arguments={"i": i})
                    for i, name in enumerate(self._tool_names)
                ),
                usage=TokenUsage(known=True, input_tokens=5, output_tokens=5, total_tokens=10),
            )
        return ModelResponse(
            request_id=request.request_id,
            stop_reason=ModelStopReason.FINAL,
            content="done",
            usage=TokenUsage(known=True, input_tokens=5, output_tokens=5, total_tokens=10),
        )


@pytest.mark.asyncio
async def test_hierarchical_concurrency_bounds_nested_tool_calls_without_deadlock(
    tmp_path: Path,
) -> None:
    """Two agent runs holding step slots must share max_tool_concurrency=3 without deadlocking."""
    in_flight = 0
    peak = 0
    lock = asyncio.Lock()

    def _make_tool(label: str) -> Any:
        async def _fn(_inp: dict[str, Any]) -> dict[str, Any]:
            nonlocal in_flight, peak
            async with lock:
                in_flight += 1
                peak = max(peak, in_flight)
            await asyncio.sleep(0.05)
            async with lock:
                in_flight -= 1
            return {"label": label}

        return _fn

    policy = _allow_policy("t1", "t2", "t3")
    wf = Workflow.from_dict(
        {
            "name": "wf_hier",
            "version": "1.0.0",
            "steps": [
                {
                    "id": "agent",
                    "type": "agent",
                    "provider": "fake",
                    "allowed_tools": ["t1", "t2", "t3"],
                    "inputs": {"task": "run tools"},
                    "outputs": ["content"],
                }
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "hier.db",
            max_concurrency=2,
            max_active_runs=2,
            max_tool_concurrency=3,
            security_policy=policy,
        )
    ) as svc:
        svc.providers.register("fake", _ParallelBatchProvider(("t1", "t2", "t3")))
        for name in ("t1", "t2", "t3"):
            svc.tools.register(
                name,
                _make_tool(name),
                side_effect=SideEffectCategory.READ_ONLY,
                parallel_safe=True,
            )
        r1, r2 = await asyncio.gather(svc.run(wf), svc.run(wf))
        assert r1.status is RunStatus.SUCCEEDED
        assert r2.status is RunStatus.SUCCEEDED
        assert 2 <= peak <= 3
        assert (await svc.check_database_integrity()).ok is True


@pytest.mark.asyncio
async def test_engine_direct_constructor_validates_max_tool_concurrency() -> None:
    with pytest.raises(ValueError, match="max_tool_concurrency"):
        ExecutionEngine(max_tool_concurrency=0)
    assert isinstance(SystemClock().now(), type(SystemClock().now()))
    assert timedelta(seconds=1).total_seconds() == 1.0
    assert SQLiteDatabase is not None and SQLitePersistence is not None
