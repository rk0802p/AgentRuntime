"""Cycle 11 tests: bounded concurrent logical runs under one database owner (IMP-025)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.exceptions import AgentRuntimeError
from agentruntime.models.execution import RunStatus
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy


def _allow_policy(*names: str, approve: tuple[str, ...] = ()) -> SecurityPolicy:
    rules: list[PolicyRule] = []
    if names:
        rules.append(
            PolicyRule(
                id="allow-list",
                effect=PolicyDecision.ALLOW,
                handler_names=names,
            )
        )
    if approve:
        rules.append(
            PolicyRule(
                id="approve-list",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=approve,
            )
        )
    return SecurityPolicy(policy_id="conc-test", version="1.0.0", rules=tuple(rules))


def _single_step_wf(name: str, fn_name: str, *, inputs: dict[str, Any] | None = None) -> Workflow:
    return Workflow.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "steps": [
                {
                    "id": "s1",
                    "type": "function",
                    "function": fn_name,
                    "inputs": inputs or {},
                    "outputs": ["ok"],
                }
            ],
        }
    )


@pytest.mark.asyncio
async def test_two_independent_runs_progress_concurrently(tmp_path: Path) -> None:
    """Barrier test: would deadlock if runs were serialized."""
    entered_a = asyncio.Event()
    entered_b = asyncio.Event()
    policy = _allow_policy("fn_a", "fn_b")

    async def fn_a(_inp: dict[str, Any]) -> dict[str, Any]:
        entered_a.set()
        await asyncio.wait_for(entered_b.wait(), timeout=2.0)
        return {"ok": "a"}

    async def fn_b(_inp: dict[str, Any]) -> dict[str, Any]:
        entered_b.set()
        await asyncio.wait_for(entered_a.wait(), timeout=2.0)
        return {"ok": "b"}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "conc.db",
            max_concurrency=4,
            security_policy=policy,
        )
    ) as svc:
        svc.functions.register("fn_a", fn_a)
        svc.functions.register("fn_b", fn_b)
        res_a, res_b = await asyncio.gather(
            svc.run(_single_step_wf("wf_a", "fn_a").definition),
            svc.run(_single_step_wf("wf_b", "fn_b").definition),
        )
        assert res_a.status is RunStatus.SUCCEEDED
        assert res_b.status is RunStatus.SUCCEEDED
        assert res_a.run_id != res_b.run_id


@pytest.mark.asyncio
async def test_failure_isolation_and_approval_pause_do_not_block_other_runs(
    tmp_path: Path,
) -> None:
    """One failing run and one WAITING_APPROVAL run must not block a healthy run."""
    policy = _allow_policy("ok_fn", "fail_fn", approve=("gated_fn",))

    async def ok_fn(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return {"ok": True}

    async def fail_fn(_inp: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("boom")

    async def gated_fn(_inp: dict[str, Any]) -> dict[str, Any]:
        return {"ok": "gated"}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "iso.db",
            max_concurrency=2,
            security_policy=policy,
        )
    ) as svc:
        svc.functions.register("ok_fn", ok_fn)
        svc.functions.register("fail_fn", fail_fn)
        svc.functions.register("gated_fn", gated_fn)

        r_ok, r_fail, r_wait = await asyncio.gather(
            svc.run(_single_step_wf("wf_ok", "ok_fn").definition),
            svc.run(_single_step_wf("wf_fail", "fail_fn").definition),
            svc.run(_single_step_wf("wf_wait", "gated_fn").definition),
        )
        assert r_ok.status is RunStatus.SUCCEEDED
        assert r_fail.status is RunStatus.FAILED
        assert r_wait.status is RunStatus.WAITING_APPROVAL


@pytest.mark.asyncio
async def test_duplicate_active_run_id_and_max_active_runs_are_enforced(
    tmp_path: Path,
) -> None:
    """Duplicate run_id raises RUN_ALREADY_ACTIVE; exceeding max_active_runs raises ENGINE_BUSY."""
    started = asyncio.Event()
    release = asyncio.Event()
    policy = _allow_policy("slow_fn")

    async def slow_fn(_inp: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.wait_for(release.wait(), timeout=2.0)
        return {"ok": True}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "dup.db",
            max_concurrency=2,
            security_policy=policy,
        )
    ) as svc:
        svc.functions.register("slow_fn", slow_fn)
        wf = _single_step_wf("wf_slow", "slow_fn").definition
        task1 = asyncio.create_task(svc.run(wf, run_id="run-fixed-1"))
        await asyncio.wait_for(started.wait(), timeout=2.0)

        with pytest.raises(AgentRuntimeError) as exc_dup:
            await svc.resume_run("run-fixed-1")
        assert exc_dup.value.code == "RUN_ALREADY_ACTIVE"

        # Tighten max_active_runs on engine to 1 while run-fixed-1 is active.
        assert svc._engine is not None
        svc._engine.max_active_runs = 1
        with pytest.raises(AgentRuntimeError) as exc_busy:
            await svc.run(wf, run_id="run-fixed-2")
        assert exc_busy.value.code == "ENGINE_BUSY"

        release.set()
        res1 = await task1
        assert res1.status is RunStatus.SUCCEEDED
        assert svc._engine.active_run_count == 0


@pytest.mark.asyncio
async def test_global_semaphore_caps_concurrent_steps_across_runs(tmp_path: Path) -> None:
    """Two runs with 2 parallel steps each must never exceed global max_concurrency=2."""
    policy = _allow_policy("work")
    in_flight = 0
    peak_in_flight = 0
    lock = asyncio.Lock()

    async def work(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal in_flight, peak_in_flight
        async with lock:
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
        await asyncio.sleep(0.05)
        async with lock:
            in_flight -= 1
        return {"ok": True}

    wf = Workflow.from_dict(
        {
            "name": "wf_two_parallel",
            "version": "1.0.0",
            "steps": [
                {"id": "p1", "type": "function", "function": "work", "outputs": ["ok"]},
                {"id": "p2", "type": "function", "function": "work", "outputs": ["ok"]},
            ],
        }
    ).definition

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "sem.db",
            max_concurrency=2,
            security_policy=policy,
        )
    ) as svc:
        svc.functions.register("work", work)
        r1, r2 = await asyncio.gather(svc.run(wf), svc.run(wf))
        assert r1.status is RunStatus.SUCCEEDED
        assert r2.status is RunStatus.SUCCEEDED
        assert peak_in_flight == 2


@pytest.mark.asyncio
async def test_independent_cancellation_leaves_other_run_succeeding(tmp_path: Path) -> None:
    """Cancelling run A must not cancel run B."""
    started_a = asyncio.Event()
    release_b = asyncio.Event()
    policy = _allow_policy("fn_a", "fn_b")

    async def fn_a(_inp: dict[str, Any]) -> dict[str, Any]:
        started_a.set()
        await asyncio.sleep(5.0)
        return {"ok": "a"}

    async def fn_b(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.wait_for(release_b.wait(), timeout=2.0)
        return {"ok": "b"}

    async with ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "cancel.db",
            max_concurrency=2,
            security_policy=policy,
        )
    ) as svc:
        svc.functions.register("fn_a", fn_a)
        svc.functions.register("fn_b", fn_b)
        task_a = asyncio.create_task(
            svc.run(_single_step_wf("wf_a", "fn_a").definition, run_id="run-cancel-a")
        )
        task_b = asyncio.create_task(
            svc.run(_single_step_wf("wf_b", "fn_b").definition, run_id="run-ok-b")
        )
        await asyncio.wait_for(started_a.wait(), timeout=2.0)
        await svc.cancel_run("run-cancel-a", reason="user cancelled A")
        release_b.set()

        res_a, res_b = await asyncio.gather(task_a, task_b)
        assert res_a.status is RunStatus.CANCELLED
        assert res_b.status is RunStatus.SUCCEEDED
