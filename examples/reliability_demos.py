"""Stage 5 offline reliability demonstrations (A, B, and C).

Run with:
    uv run python examples/reliability_demos.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import RetryPolicy, StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.reliability import CategorizedError, ErrorCategory
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

_TEST_ALLOW_ALL = SecurityPolicy(
    policy_id="test-allow-all",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


async def _demo_a_transient_failure(work_dir: Path) -> dict[str, Any]:
    db_path = work_dir / "demo_a.db"
    calls = 0

    def flaky(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise CategorizedError(
                f"transient transport error on attempt {calls}",
                category=ErrorCategory.TRANSIENT_TRANSPORT,
                retry_after=0.01,
            )
        return {"value": "recovered", "attempt": calls}

    funcs = FunctionRegistry()
    funcs.register("demo.flaky", flaky, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="demo-a-transient",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.FUNCTION,
                function="demo.flaky",
                outputs=("value", "attempt"),
                retry_policy=RetryPolicy(max_attempts=3, initial_delay_seconds=0.01),
            ),
        ),
    )
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs, persistence=persistence, security_policy=_TEST_ALLOW_ALL
        )
        res = await engine.run(wf)
        schedules = await persistence.get_retry_schedules(res.run_id)
        return {
            "status": res.status.value,
            "attempts": len(res.attempts),
            "retry_schedule_count": len(schedules),
            "scheduled_times": [
                s.scheduled_retry_at.isoformat() for s in schedules if s.scheduled_retry_at
            ],
        }


async def _demo_b_cooperative_idempotent(work_dir: Path) -> dict[str, Any]:
    db_path = work_dir / "demo_b.db"
    fixture_log = work_dir / "demo_b_effects.jsonl"
    applied: dict[str, str] = {}
    calls = 0

    def charge(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        key = str(inp["idempotency_key"])
        if key not in applied:
            eff = f"eff_{key}"
            applied[key] = eff
            with fixture_log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"effect_id": eff, "idempotency_key": key}) + "\n")
        if calls == 1:
            raise CategorizedError(
                "dropped after external apply",
                category=ErrorCategory.TEMPORARY_SERVICE,
                retry_after=0.01,
            )
        return {"effect_id": applied[key]}

    tools = ToolRegistry()
    tools.register("demo.charge", charge, side_effect=SideEffectCategory.IDEMPOTENT)
    wf = WorkflowDefinition(
        name="demo-b-idempotent",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.TOOL,
                tool="demo.charge",
                outputs=("effect_id",),
                retry_policy=RetryPolicy(max_attempts=3, initial_delay_seconds=0.01),
            ),
        ),
    )
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools, persistence=SQLitePersistence(db), security_policy=_TEST_ALLOW_ALL
        )
        res = await engine.run(wf)
        effects = [ln for ln in fixture_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return {
            "status": res.status.value,
            "attempts": len(res.attempts),
            "external_effects": len(effects),
            "logical_operation_id": res.attempts[0].logical_operation_id,
        }


async def _demo_c_ambiguous_non_idempotent(work_dir: Path) -> dict[str, Any]:
    db_path = work_dir / "demo_c.db"

    async def send_once(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(5.0)
        return {"sent": True}

    tools = ToolRegistry()
    tools.register("demo.send_once", send_once, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    wf = WorkflowDefinition(
        name="demo-c-ambiguous",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.TOOL,
                tool="demo.send_once",
                outputs=("sent",),
                retry_policy=RetryPolicy(max_attempts=3, attempt_timeout_seconds=0.05),
            ),
        ),
    )
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools, persistence=SQLitePersistence(db), security_policy=_TEST_ALLOW_ALL
        )
        res = await engine.run(wf)
        return {
            "status": res.status.value,
            "step_status": res.step_statuses["s1"].value,
            "attempts": len(res.attempts),
        }


async def _main(work_dir: Path) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "demo_a": await _demo_a_transient_failure(work_dir),
        "demo_b": await _demo_b_cooperative_idempotent(work_dir),
        "demo_c": await _demo_c_ambiguous_non_idempotent(work_dir),
    }
    print(json.dumps(summary, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentRuntime Stage 5 reliability demos")
    parser.add_argument("--work-dir", type=Path, default=None)
    args = parser.parse_args()
    if args.work_dir is not None:
        asyncio.run(_main(args.work_dir))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(_main(Path(tmp)))


if __name__ == "__main__":
    main()
