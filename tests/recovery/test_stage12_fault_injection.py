"""Stage 12 comprehensive fault-injection, repeated crash-recovery, and stress tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

from agentruntime import Runtime
from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import ApprovalError, InvalidStateTransitionError
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ApprovalRequirement,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.ownership import DatabaseOwnerLock
from agentruntime.replay.models import ReplayVerificationStatus
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

pytestmark = [pytest.mark.recovery]

_ALLOW_ALL = SecurityPolicy(
    policy_id="s12-allow",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


async def _assert_db_invariants(db_path: Path, run_id: str) -> None:
    """Independently verify SQLite integrity, FKs, and monotonic event sequences."""
    async with aiosqlite.connect(str(db_path)) as conn:
        cur = await conn.execute("PRAGMA integrity_check")
        assert (await cur.fetchone())[0] == "ok"  # type: ignore[index]
        cur = await conn.execute("PRAGMA foreign_keys = ON")
        cur = await conn.execute("PRAGMA foreign_key_check")
        assert await cur.fetchall() == []
        cur = await conn.execute(
            "SELECT sequence FROM execution_events WHERE run_id = ? ORDER BY sequence ASC",
            (run_id,),
        )
        seqs = [row[0] for row in await cur.fetchall()]
        assert seqs == list(range(1, len(seqs) + 1)), f"Non-monotonic sequences: {seqs}"


def test_stage12_repeated_crash_recovery_5_reps(tmp_path: Path) -> None:
    """5 independent subprocess kills after step s1 commits preserve s1 across resume."""
    for rep in range(5):
        db_path = tmp_path / f"crash_rep_{rep}.db"
        marker_path = tmp_path / f"s1_count_{rep}.txt"
        crash_script = f"""
import asyncio, os
from pathlib import Path
from agentruntime import Runtime
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    RetryPolicy, StepDefinition, StepDependency, StepType, WorkflowDefinition,
)
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry

async def main():
    marker = Path(r"{marker_path}")
    def s1(inp):
        n = int(marker.read_text()) if marker.exists() else 0
        marker.write_text(str(n + 1))
        return {{"x": 42}}
    def s2(inp):
        os._exit(91)
    fns = FunctionRegistry()
    fns.register("f.s1", s1, side_effect=SideEffectCategory.PURE)
    fns.register("f.s2", s2, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="rep_crash",
        version="1.0.0",
        steps=(
            StepDefinition(id="s1", type=StepType.FUNCTION, function="f.s1", outputs=("x",)),
            StepDefinition(
                id="s2",
                type=StepType.FUNCTION,
                function="f.s2",
                depends_on=(StepDependency(step_id="s1"),),
                retry_policy=RetryPolicy(
                    max_attempts=2, initial_delay_seconds=0.0, max_delay_seconds=0.0
                ),
            ),
        ),
    )
    pol = SecurityPolicy(
        policy_id="p", version="1.0.0", rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),)
    )
    async with Runtime(
        database=Path(r"{db_path}"), max_concurrency=1, security_policy=pol, function_registry=fns
    ) as rt:
        await rt.run(wf)

asyncio.run(main())
"""
        proc = subprocess.run([sys.executable, "-c", crash_script], capture_output=True, text=True)
        assert proc.returncode == 91, proc.stderr
        assert int(marker_path.read_text()) == 1

        async def _resume(db_p: Path = db_path, m_p: Path = marker_path) -> str:
            def s1(inp: dict[str, Any]) -> dict[str, Any]:
                n = int(m_p.read_text())
                m_p.write_text(str(n + 1))
                return {"x": 42}

            def s2(inp: dict[str, Any]) -> dict[str, Any]:
                return {"y": 99}

            fns = FunctionRegistry()
            fns.register("f.s1", s1, side_effect=SideEffectCategory.PURE)
            fns.register("f.s2", s2, side_effect=SideEffectCategory.PURE)
            async with Runtime(
                database=db_p,
                max_concurrency=1,
                security_policy=_ALLOW_ALL,
                function_registry=fns,
            ) as rt:
                interrupted = await rt.service.engine.list_interrupted_runs()
                assert len(interrupted) == 1
                res = await rt.resume(interrupted[0])
                assert res.status is RunStatus.SUCCEEDED
                assert int(m_p.read_text()) == 1  # s1 was NOT re-executed
                return interrupted[0]

        run_id = asyncio.run(_resume())
        asyncio.run(_assert_db_invariants(db_path, run_id))


def test_stage12_real_subprocess_kill_during_approval_wait(tmp_path: Path) -> None:
    """Hard os._exit(92) while WAITING_APPROVAL preserves request and executes once on approve."""
    db_path = tmp_path / "approval_kill.db"
    effect_file = tmp_path / "effect.jsonl"
    crash_script = f"""
import asyncio, json, os
from pathlib import Path
from agentruntime import Runtime
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ApprovalRequirement, StepDefinition, StepType, WorkflowDefinition,
)
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry

async def main():
    eff = Path(r"{effect_file}")
    def do_write(inp):
        with eff.open("a", encoding="utf-8") as f:
            f.write(json.dumps({{"ok": True}}) + "\\n")
        return {{"written": True}}
    tools = ToolRegistry()
    tools.register("ops.write", do_write, side_effect=SideEffectCategory.IDEMPOTENT)
    wf = WorkflowDefinition(
        name="appr_kill",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="write_step",
                type=StepType.TOOL,
                tool="ops.write",
                approval=ApprovalRequirement.REQUIRED,
            ),
        ),
    )
    pol = SecurityPolicy(
        policy_id="p",
        version="1.0.0",
        rules=(PolicyRule(
            id="req", handler_names=("ops.write",), effect=PolicyDecision.REQUIRE_APPROVAL
        ),),
    )
    async with Runtime(database=Path(r"{db_path}"), security_policy=pol, tool_registry=tools) as rt:
        paused = await rt.run(wf)
        assert paused.status is RunStatus.WAITING_APPROVAL
        os._exit(92)

asyncio.run(main())
"""
    proc = subprocess.run([sys.executable, "-c", crash_script], capture_output=True, text=True)
    assert proc.returncode == 92, proc.stderr
    assert not effect_file.exists()

    async def _recover_and_approve() -> str:
        def do_write(inp: dict[str, Any]) -> dict[str, Any]:
            with effect_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ok": True}) + "\n")
            return {"written": True}

        tools = ToolRegistry()
        tools.register("ops.write", do_write, side_effect=SideEffectCategory.IDEMPOTENT)
        pol = SecurityPolicy(
            policy_id="p",
            version="1.0.0",
            rules=(
                PolicyRule(
                    id="req", handler_names=("ops.write",), effect=PolicyDecision.REQUIRE_APPROVAL
                ),
            ),
        )
        async with Runtime(database=db_path, security_policy=pol, tool_registry=tools) as rt:
            pending = await rt.list_pending_approvals()
            assert len(pending) == 1
            run_id = pending[0].request.run_id
            await rt.approve(pending[0].request.approval_id, decided_by="op-s12", note="approved")
            done = await rt.resume(run_id)
            assert done.status is RunStatus.SUCCEEDED
            lines = effect_file.read_text(encoding="utf-8").strip().splitlines()
            assert len(lines) == 1
            return run_id

    run_id = asyncio.run(_recover_and_approve())
    asyncio.run(_assert_db_invariants(db_path, run_id))


def test_stage12_cooperative_idempotency_after_crash_single_effect(tmp_path: Path) -> None:
    """Crash after external effect with cooperative idempotency key yields exactly 1 effect."""
    db_path = tmp_path / "idem_crash.db"
    outbox_path = tmp_path / "outbox.jsonl"
    crash_script = f"""
import asyncio, json, os
from pathlib import Path
from agentruntime import Runtime
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import RetryPolicy, StepDefinition, StepType, WorkflowDefinition
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry

async def main():
    outbox = Path(r"{outbox_path}")
    def coop_send(inp):
        key = inp.get("idempotency_key", "fixed-op-key")
        rows = outbox.read_text().splitlines() if outbox.exists() else []
        existing = [json.loads(line) for line in rows if line.strip()]
        if not any(r["key"] == key for r in existing):
            with outbox.open("a", encoding="utf-8") as f:
                f.write(json.dumps({{"key": key}}) + "\\n")
        os._exit(93)
    tools = ToolRegistry()
    tools.register("msg.send", coop_send, side_effect=SideEffectCategory.IDEMPOTENT)
    wf = WorkflowDefinition(
        name="coop_idem",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="send",
                type=StepType.TOOL,
                tool="msg.send",
                inputs={{"idempotency_key": "stable-key-001"}},
                retry_policy=RetryPolicy(
                    max_attempts=2, initial_delay_seconds=0.0, max_delay_seconds=0.0
                ),
            ),
        ),
    )
    pol = SecurityPolicy(
        policy_id="p", version="1.0.0", rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),)
    )
    async with Runtime(database=Path(r"{db_path}"), security_policy=pol, tool_registry=tools) as rt:
        await rt.run(wf)

asyncio.run(main())
"""
    proc = subprocess.run([sys.executable, "-c", crash_script], capture_output=True, text=True)
    assert proc.returncode == 93, proc.stderr
    assert len(outbox_path.read_text(encoding="utf-8").strip().splitlines()) == 1

    async def _resume_idem() -> str:
        invocations = 0

        def coop_send(inp: dict[str, Any]) -> dict[str, Any]:
            nonlocal invocations
            invocations += 1
            key = inp.get("idempotency_key", "fixed-op-key")
            existing = (
                [json.loads(line) for line in outbox_path.read_text().splitlines() if line.strip()]
                if outbox_path.exists()
                else []
            )
            if not any(r["key"] == key for r in existing):
                with outbox_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"key": key}) + "\n")
                return {"sent": True, "deduplicated": False}
            return {"sent": True, "deduplicated": True}

        tools = ToolRegistry()
        tools.register("msg.send", coop_send, side_effect=SideEffectCategory.IDEMPOTENT)
        async with Runtime(database=db_path, security_policy=_ALLOW_ALL, tool_registry=tools) as rt:
            interrupted = await rt.service.engine.list_interrupted_runs()
            assert len(interrupted) == 1
            done = await rt.resume(interrupted[0])
            assert done.status is RunStatus.SUCCEEDED
            assert invocations == 1
            assert done.step_outputs["send"]["deduplicated"] is True
            assert len(outbox_path.read_text(encoding="utf-8").strip().splitlines()) == 1
            return interrupted[0]

    run_id = asyncio.run(_resume_idem())
    asyncio.run(_assert_db_invariants(db_path, run_id))


def test_stage12_windows_owner_lock_kill_and_reacquire_10_reps(tmp_path: Path) -> None:
    """Killing a lock-holding subprocess allows reliable reacquisition without stale lockouts."""
    db_path = tmp_path / "lock_probe.db"
    for i in range(10):
        ready = tmp_path / f"ready_{i}.flag"
        code = (
            "import time; from pathlib import Path; "
            "from agentruntime.persistence.ownership import DatabaseOwnerLock; "
            f"lock = DatabaseOwnerLock(r'{db_path}'); lock.acquire(); "
            f"Path(r'{ready}').write_text('ok'); time.sleep(10)"
        )
        proc = subprocess.Popen([sys.executable, "-c", code])
        deadline = time.monotonic() + 5.0
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists(), f"Iteration {i}: child never acquired lock"
        proc.kill()
        proc.wait(timeout=5)
        with DatabaseOwnerLock(db_path):
            pass


async def test_stage12_bounded_concurrency_stress_wide_and_linear_dags(tmp_path: Path) -> None:
    """100-step linear DAG (in-memory) and 24-step wide DAG (SQLite) keep all invariants."""
    # 100-step linear DAG (in-memory)
    fns = FunctionRegistry()
    fns.register(
        "stress.inc", lambda inp: {"v": int(inp["v"]) + 1}, side_effect=SideEffectCategory.PURE
    )
    linear_steps = tuple(
        StepDefinition(
            id=f"l{i}",
            type=StepType.FUNCTION,
            function="stress.inc",
            depends_on=(StepDependency(step_id=f"l{i - 1}"),) if i > 0 else (),
            inputs={"v": i},
        )
        for i in range(100)
    )
    engine = ExecutionEngine(function_registry=fns, max_concurrency=4, security_policy=_ALLOW_ALL)
    res_lin = await engine.run(
        WorkflowDefinition(name="lin100", version="1.0.0", steps=linear_steps)
    )
    assert res_lin.status is RunStatus.SUCCEEDED
    assert res_lin.outputs["l99"]["v"] == 100

    # 24-step wide DAG (SQLite, max_concurrency=4)
    db_path = tmp_path / "wide24.db"
    wide_steps = tuple(
        StepDefinition(
            id=f"w{i}",
            type=StepType.FUNCTION,
            function="stress.inc",
            inputs={"v": i},
        )
        for i in range(24)
    )
    async with Runtime(
        database=db_path, max_concurrency=4, security_policy=_ALLOW_ALL, function_registry=fns
    ) as rt:
        res_w = await rt.run(WorkflowDefinition(name="wide24", version="1.0.0", steps=wide_steps))
        assert res_w.status is RunStatus.SUCCEEDED
        assert res_w.raw.max_observed_concurrency <= 4
        assert len(res_w.step_outputs) == 24
        await _assert_db_invariants(db_path, res_w.id)


async def test_stage12_concurrent_approval_decisions_single_winner(tmp_path: Path) -> None:
    """Two concurrent approve/reject calls result in exactly 1 winner and 1 ApprovalError."""
    db_path = tmp_path / "race_appr.db"
    tools = ToolRegistry()
    tools.register("ops.act", lambda _: {"ok": True}, side_effect=SideEffectCategory.IDEMPOTENT)
    pol = SecurityPolicy(
        policy_id="p",
        version="1.0.0",
        rules=(
            PolicyRule(id="r", handler_names=("ops.act",), effect=PolicyDecision.REQUIRE_APPROVAL),
        ),
    )
    wf = WorkflowDefinition(
        name="race_appr",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="act", type=StepType.TOOL, tool="ops.act", approval=ApprovalRequirement.REQUIRED
            ),
        ),
    )
    async with Runtime(database=db_path, security_policy=pol, tool_registry=tools) as rt:
        paused = await rt.run(wf)
        aid = (await rt.list_pending_approvals(run_id=paused.id))[0].request.approval_id
        results = await asyncio.gather(
            rt.approve(aid, decided_by="op-a", note="yes"),
            rt.reject(aid, decided_by="op-b", note="no"),
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        assert len(errors) == 1
        assert isinstance(errors[0], (ApprovalError, InvalidStateTransitionError))
        await _assert_db_invariants(db_path, paused.id)


async def test_stage12_future_schema_rejected_and_replay_tripwire(tmp_path: Path) -> None:
    """Future schema version is rejected cleanly; replay fires no tripwires or DB writes."""
    # Future schema rejection
    fut_db = tmp_path / "future.db"
    db = SQLiteDatabase(fut_db)
    await db.open()
    await db.close()
    async with aiosqlite.connect(str(fut_db)) as conn:
        await conn.execute(
            "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
            "VALUES (999, 'future', 'deadbeef', '2099-01-01T00:00:00Z')"
        )
        await conn.commit()
    with pytest.raises(Exception, match=r"999|newer|unsupported"):
        db2 = SQLiteDatabase(fut_db)
        await db2.open()
        await db2.close()

    # Replay tripwire & DB immutability
    db_path = tmp_path / "replay_tripwire.db"
    fns = FunctionRegistry()
    fns.register("t.fn", lambda _: {"ans": 7}, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="trip",
        version="1.0.0",
        steps=(StepDefinition(id="s1", type=StepType.FUNCTION, function="t.fn", outputs=("ans",)),),
    )
    async with Runtime(database=db_path, security_policy=_ALLOW_ALL, function_registry=fns) as rt:
        run_id = (await rt.run(wf)).id

    before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()

    def tripwire(_: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("TRIPWIRE: replay MUST NOT invoke handlers!")

    trip_fns = FunctionRegistry()
    trip_fns.register("t.fn", tripwire, side_effect=SideEffectCategory.PURE)
    async with Runtime(
        database=db_path, read_only=True, security_policy=_ALLOW_ALL, function_registry=trip_fns
    ) as rt_ro:
        rep = await rt_ro.replay(run_id)
        assert rep.verification_status is ReplayVerificationStatus.VERIFIED
        assert rep.live_model_calls == 0
        assert rep.live_tool_calls == 0
        assert rep.mcp_connections == 0

    after_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert after_sha == before_sha
