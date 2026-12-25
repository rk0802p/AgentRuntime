"""Cycle 19 tests: opt-in subprocess-isolated handler execution adapter (IMP-033)."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.models.execution import RunStatus, StepStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.reliability.errors import CategorizedError
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import HandlerExecutionError
from agentruntime.tools.subprocess_runner import (
    SubprocessHandlerConfig,
    make_subprocess_handler,
)


def _write_helper_module(tmp_path: Path) -> str:
    mod_name = "ar_subproc_fixture_mod"
    mod_file = tmp_path / f"{mod_name}.py"
    mod_file.write_text(
        """
import os, time

def echo_env(inp):
    return {
        "echo": inp["msg"],
        "has_secret": "AR_TEST_SECRET_DO_NOT_LEAK" in os.environ,
        "has_allowed": os.environ.get("AR_TEST_ALLOWED_VAR"),
        "pid": os.getpid(),
    }

def sleep_forever(_inp):
    time.sleep(30.0)
    return {"ok": True}

def huge_output(_inp):
    return {"blob": "x" * 2048}

def raise_boom(_inp):
    raise ValueError("worker exploded")
""",
        encoding="utf-8",
    )
    return mod_name


@pytest.mark.asyncio
async def test_subprocess_handler_executes_isolates_env_and_measures_latency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = _write_helper_module(tmp_path)
    monkeypatch.setenv("AR_TEST_SECRET_DO_NOT_LEAK", "super-secret")
    monkeypatch.setenv("AR_TEST_ALLOWED_VAR", "visible")
    existing_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv(
        "PYTHONPATH",
        f"{tmp_path}{os.pathsep}{existing_pp}" if existing_pp else str(tmp_path),
    )

    handler = make_subprocess_handler(
        f"{mod_name}:echo_env",
        config=SubprocessHandlerConfig(
            timeout_seconds=10.0,
            env_allowlist=("AR_TEST_ALLOWED_VAR",),
        ),
    )
    t0 = time.perf_counter()
    res = await handler({"msg": "hello"})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res["echo"] == "hello"
    assert res["has_secret"] is False
    assert res["has_allowed"] == "visible"
    assert res["pid"] != os.getpid()
    assert elapsed_ms < 5000.0


@pytest.mark.asyncio
async def test_subprocess_handler_preempts_blocking_sync_code_and_classifies_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = _write_helper_module(tmp_path)
    existing_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv(
        "PYTHONPATH",
        f"{tmp_path}{os.pathsep}{existing_pp}" if existing_pp else str(tmp_path),
    )

    handler = make_subprocess_handler(
        f"{mod_name}:sleep_forever",
        config=SubprocessHandlerConfig(timeout_seconds=0.35, graceful_shutdown_seconds=0.2),
    )
    t0 = time.perf_counter()
    with pytest.raises(CategorizedError) as exc_info:
        await handler({})
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0
    assert exc_info.value.code == "SUBPROCESS_TIMEOUT"
    assert exc_info.value.outcome_unknown is True

    # Wired into a NON_IDEMPOTENT tool step -> scheduler preserves UNKNOWN_OUTCOME.
    policy = SecurityPolicy(
        policy_id="subproc-p",
        version="1.0.0",
        rules=(PolicyRule(id="allow", effect=PolicyDecision.ALLOW, handler_names=("slow_ext",)),),
    )
    wf = Workflow.from_dict(
        {
            "name": "wf_subproc_unknown",
            "version": "1.0.0",
            "steps": [{"id": "s1", "type": "tool", "tool": "slow_ext"}],
        }
    ).definition
    async with ApplicationService(
        RuntimeConfiguration(database=tmp_path / "sub.db", security_policy=policy)
    ) as svc:
        svc.tools.register("slow_ext", handler, side_effect=SideEffectCategory.NON_IDEMPOTENT)
        res = await svc.run(wf)
        assert res.status is RunStatus.WAITING_RECONCILIATION
        assert res.step_statuses["s1"] is StepStatus.UNKNOWN_OUTCOME


@pytest.mark.asyncio
async def test_subprocess_handler_cancellation_bounds_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = _write_helper_module(tmp_path)
    existing_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv(
        "PYTHONPATH",
        f"{tmp_path}{os.pathsep}{existing_pp}" if existing_pp else str(tmp_path),
    )

    # Invalid entrypoint rejected eagerly.
    with pytest.raises(ValueError, match="module:qualname"):
        make_subprocess_handler("import os; os.system('id')")

    # Input size cap enforced before spawning process.
    small_in = make_subprocess_handler(
        f"{mod_name}:echo_env",
        config=SubprocessHandlerConfig(max_input_bytes=256),
    )
    with pytest.raises(HandlerExecutionError) as exc_in:
        await small_in({"msg": "a" * 512})
    assert exc_in.value.code == "SUBPROCESS_INPUT_TOO_LARGE"

    # Output size cap enforced and kills worker cleanly.
    small_out = make_subprocess_handler(
        f"{mod_name}:huge_output",
        config=SubprocessHandlerConfig(max_output_bytes=256),
    )
    with pytest.raises(HandlerExecutionError) as exc_out:
        await small_out({})
    assert exc_out.value.code == "SUBPROCESS_OUTPUT_TOO_LARGE"

    # Worker exception surfaced cleanly without crashing host.
    failing = make_subprocess_handler(f"{mod_name}:raise_boom")
    with pytest.raises(HandlerExecutionError) as exc_boom:
        await failing({})
    assert exc_boom.value.code == "SUBPROCESS_HANDLER_ERROR"
    assert "worker exploded" in exc_boom.value.message

    # Task cancellation terminates blocking subprocess promptly.
    sleeper = make_subprocess_handler(
        f"{mod_name}:sleep_forever",
        config=SubprocessHandlerConfig(timeout_seconds=30.0, graceful_shutdown_seconds=0.2),
    )
    t0 = time.perf_counter()
    task = asyncio.create_task(sleeper({}))
    await asyncio.sleep(0.25)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (time.perf_counter() - t0) < 3.0
    assert sys.executable
    assert isinstance({}, dict)
