"""Lightweight offline release smoke test for AgentRuntime.

Runs without paid API credentials, using a temporary directory and synthetic inputs.
Verifies:
- Package import and version consistency against installed metadata
- Workflow validation and deterministic execution
- Durable SQLite persistence and read-only inspection
- Persistent human approval gate (pause -> approve -> resume)
- Side-effect-free historical replay
- Optional extras availability reporting
"""

from __future__ import annotations

import asyncio
import importlib.util
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Any

import agentruntime
from agentruntime import Runtime, Workflow
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.replay.models import ReplayMode
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def _detect_extras() -> dict[str, bool]:
    checks = {
        "cli": ("typer", "rich"),
        "api": ("fastapi", "uvicorn"),
        "mcp": ("mcp",),
        "otel": ("opentelemetry.sdk",),
    }
    return {extra: all(_has_module(mod) for mod in mods) for extra, mods in checks.items()}


async def run_smoke_test() -> dict[str, Any]:
    pkg_version = agentruntime.__version__
    meta_version = version("agentruntime")
    assert pkg_version == meta_version, f"Version mismatch: {pkg_version} != {meta_version}"

    calls: dict[str, int] = {"compute": 0, "sensitive": 0}

    def compute(inp: dict[str, Any]) -> dict[str, Any]:
        calls["compute"] += 1
        return {"doubled": int(inp["x"]) * 2}

    def sensitive_action(inp: dict[str, Any]) -> dict[str, Any]:
        calls["sensitive"] += 1
        return {"applied": inp["value"]}

    policy = SecurityPolicy(
        policy_id="release-smoke",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-compute",
                effect=PolicyDecision.ALLOW,
                handler_names=("math.double",),
            ),
            PolicyRule(
                id="approve-sensitive",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("action.apply",),
            ),
        ),
    )

    workflow = Workflow.from_dict(
        {
            "name": "release_smoke_wf",
            "version": "1.0.0",
            "description": "Lightweight offline smoke workflow.",
            "steps": [
                {
                    "id": "double",
                    "type": "function",
                    "function": "math.double",
                    "inputs": {"x": 21},
                    "outputs": ["doubled"],
                },
                {
                    "id": "apply",
                    "type": "function",
                    "function": "action.apply",
                    "depends_on": [{"step_id": "double", "required_output": "doubled"}],
                    "input_refs": {"value": {"step_id": "double", "output_key": "doubled"}},
                    "outputs": ["applied"],
                },
            ],
        }
    )

    with tempfile.TemporaryDirectory(prefix="agentruntime-smoke-") as tmp:
        db_path = Path(tmp) / "smoke.db"

        async with Runtime(
            database=db_path,
            max_concurrency=2,
            security_policy=policy,
        ) as runtime:
            runtime.register_function("math.double", compute)
            runtime.register_function(
                "action.apply",
                sensitive_action,
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            )

            order = runtime.validate(workflow)
            assert order == ["double", "apply"], f"Unexpected order: {order}"

            paused = await runtime.run(
                workflow,
                inputs={"x": 21},
                idempotency_key="smoke-run-001",
            )
            assert paused.status == RunStatus.WAITING_APPROVAL, (
                f"Expected pause, got {paused.status}"
            )
            assert calls == {"compute": 1, "sensitive": 0}, f"Unexpected calls: {calls}"

            pending = await runtime.list_pending_approvals(run_id=paused.id)
            assert len(pending) == 1, f"Expected 1 pending approval, got {len(pending)}"
            await runtime.approve(
                pending[0].request.approval_id,
                decided_by="smoke-operator",
                note="Authorized in release smoke test",
            )

            finished = await runtime.resume(paused.id)
            assert finished.status == RunStatus.SUCCEEDED, (
                f"Expected success, got {finished.status}"
            )
            assert calls == {"compute": 1, "sensitive": 1}, f"Unexpected calls: {calls}"

        # Read-only inspection + side-effect-free replay in a fresh context
        async with Runtime(database=db_path, read_only=True) as ro:
            inspected = await ro.inspect_run(finished.id)
            assert inspected.status == RunStatus.SUCCEEDED
            events = await ro.list_events(finished.id, limit=100)
            assert events.total_matching > 0
            replay = await ro.replay(finished.id, mode=ReplayMode.FULL_RECORDED)
            assert replay.verification_status.value == "verified", (
                f"Replay status was {replay.verification_status.value}"
            )
            assert calls == {"compute": 1, "sensitive": 1}, "Replay triggered live calls!"

    extras = _detect_extras()
    return {
        "version": pkg_version,
        "status": "passed",
        "calls": calls,
        "replay_status": replay.verification_status.value,
        "extras": extras,
    }


def main() -> None:
    result = asyncio.run(run_smoke_test())
    print(
        f"SMOKE_OK version={result['version']} "
        f"replay={result['replay_status']} extras={result['extras']}"
    )


if __name__ == "__main__":
    main()
