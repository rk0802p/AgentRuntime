"""Stage 5 reliability middleware, deadlines, idempotency, and cancellation tests."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import IdempotencyConflictError, RecoveryError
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
    CategorizedError,
    ErrorCategory,
    ReconciliationResult,
    ReconciliationStatus,
    classify_exception,
    compute_backoff_delay,
    evaluate_retry_policy,
    parse_retry_after,
    reconcile_with_bounds,
)
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

_TEST_ALLOW_ALL = SecurityPolicy(
    policy_id="test-allow-all",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


class _FixedClock:
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


class _FixedRng:
    def __init__(self, value: float) -> None:
        self._value = value

    def random(self) -> float:
        return self._value


def _single_fn_wf(
    *,
    name: str = "rel-single",
    fn: str = "op",
    policy: RetryPolicy | None = None,
    runtime_timeout: float = 60.0,
) -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        runtime=RuntimeConfig(max_concurrency=4, timeout_seconds=runtime_timeout),
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.FUNCTION,
                function=fn,
                outputs=("ok",),
                retry_policy=policy or RetryPolicy(max_attempts=1),
            ),
        ),
    )


def _single_tool_wf(
    *,
    name: str = "rel-tool",
    tool: str = "ext",
    policy: RetryPolicy | None = None,
) -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        runtime=RuntimeConfig(max_concurrency=2, timeout_seconds=60.0),
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.TOOL,
                tool=tool,
                outputs=("effect_id",),
                retry_policy=policy or RetryPolicy(max_attempts=3, initial_delay_seconds=0.01),
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Error classification & backoff unit tests
# ---------------------------------------------------------------------------


def test_parse_retry_after_variants() -> None:
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    assert parse_retry_after(None, now=now).delay_seconds is None
    assert parse_retry_after(None, now=now).valid is True
    assert parse_retry_after(5, now=now).delay_seconds == 5.0
    assert parse_retry_after("12.5", now=now).delay_seconds == 12.5
    assert parse_retry_after("Mon, 01 Jun 2026 12:00:30 GMT", now=now).delay_seconds == 30.0
    # Past HTTP-date clamps to 0.0 safely.
    assert parse_retry_after("Mon, 01 Jun 2026 11:59:00 GMT", now=now).delay_seconds == 0.0
    # Invalid values are explicitly flagged rather than silently becoming 0.
    for bad in (-1, float("nan"), float("inf"), "not-a-date", "", True):
        res = parse_retry_after(bad, now=now)
        assert res.valid is False
        assert res.delay_seconds is None


def test_backoff_respects_server_retry_after_without_capping_down() -> None:
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    policy = RetryPolicy(
        max_attempts=5,
        initial_delay_seconds=1.0,
        max_delay_seconds=4.0,
        backoff_multiplier=2.0,
        jitter_ratio=0.25,
    )
    dec = compute_backoff_delay(
        policy,
        attempt_number=1,
        now=now,
        rng=_FixedRng(0.5),
        retry_after=15.0,
    )
    assert dec.retry_after_valid is True
    assert dec.retry_after_seconds == 15.0
    # Must NOT be capped down to policy.max_delay_seconds (4.0).
    assert dec.delay_seconds == 15.0
    assert dec.scheduled_at == now + timedelta(seconds=15.0)


def test_backoff_deterministic_jitter_and_no_overflow() -> None:
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    policy = RetryPolicy(
        max_attempts=20,
        initial_delay_seconds=1.0,
        max_delay_seconds=10.0,
        backoff_multiplier=10.0,
        jitter_ratio=0.2,
    )
    d1 = compute_backoff_delay(policy, attempt_number=2, now=now, rng=_FixedRng(0.5))
    d2 = compute_backoff_delay(policy, attempt_number=2, now=now, rng=_FixedRng(0.5))
    assert d1.delay_seconds == d2.delay_seconds
    assert d1.delay_seconds == 10.0  # capped cleanly, no overflow
    d_high = compute_backoff_delay(policy, attempt_number=20, now=now, rng=_FixedRng(1.0))
    assert d_high.delay_seconds == 10.0


def test_transient_error_never_authorizes_retry_of_non_idempotent_operation() -> None:
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    exc = CategorizedError("503 unavailable", category=ErrorCategory.TEMPORARY_SERVICE)
    classified = classify_exception(exc, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    decision = evaluate_retry_policy(
        classified=classified,
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
        policy=RetryPolicy(max_attempts=5, initial_delay_seconds=0.1),
        attempt_number=1,
        now=now,
    )
    assert decision.should_retry is False


def test_error_classification_ignores_exception_message_text() -> None:
    exc = RuntimeError("timeout 503 rate limit retry please!")
    classified = classify_exception(exc, side_effect=SideEffectCategory.PURE)
    assert classified.category is ErrorCategory.HANDLER_FAILURE
    assert classified.retryable_hint is False


# ---------------------------------------------------------------------------
# Retry execution, scheduling, and restart persistence tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_retry_transient_then_success_persists_schedules(tmp_path: Path) -> None:
    db_path = tmp_path / "retry_ok.db"
    attempts = 0

    def flaky(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise CategorizedError(
                f"temporary failure #{attempts}",
                category=ErrorCategory.TEMPORARY_SERVICE,
                retry_after=0.01,
            )
        return {"ok": True, "attempts": attempts}

    funcs = FunctionRegistry()
    funcs.register("flaky", flaky, side_effect=SideEffectCategory.PURE)
    wf = _single_fn_wf(
        fn="flaky",
        policy=RetryPolicy(
            max_attempts=3,
            initial_delay_seconds=0.01,
            max_delay_seconds=1.0,
            jitter_ratio=0.1,
        ),
    )

    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=persistence,
            rng=_FixedRng(0.5),
            security_policy=_TEST_ALLOW_ALL,
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert res.outputs["s1"]["attempts"] == 3
        assert len(res.attempts) == 3
        schedules = await persistence.get_retry_schedules(res.run_id)
        assert len(schedules) == 2
        assert all(s.status == "dispatched" for s in schedules)
        assert all(s.retry_after_seconds == 0.01 for s in schedules)
        assert {e.event_type for e in res.events} >= {
            EventType.RETRY_SCHEDULED,
            EventType.STEP_WAITING_RETRY,
        }


@pytest.mark.integration
async def test_retry_permanent_error_fails_immediately(tmp_path: Path) -> None:
    db_path = tmp_path / "retry_perm.db"
    calls = 0

    def bad(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise CategorizedError("bad token", category=ErrorCategory.AUTHENTICATION_FAILURE)

    funcs = FunctionRegistry()
    funcs.register("bad", bad, side_effect=SideEffectCategory.PURE)
    wf = _single_fn_wf(
        fn="bad",
        policy=RetryPolicy(max_attempts=5, initial_delay_seconds=0.01),
    )

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.FAILED
        assert calls == 1
        assert len(res.attempts) == 1


@pytest.mark.integration
async def test_retry_waiting_releases_execution_slot() -> None:
    other_ran_during_wait = False
    retry_started = asyncio.Event()
    calls = 0

    async def retrying_step(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            retry_started.set()
            raise CategorizedError(
                "transient",
                category=ErrorCategory.TRANSIENT_TRANSPORT,
            )
        return {"ok": True}

    async def other_step(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal other_ran_during_wait
        await retry_started.wait()
        other_ran_during_wait = True
        return {"done": True}

    funcs = FunctionRegistry()
    funcs.register("retrying", retrying_step, side_effect=SideEffectCategory.PURE)
    funcs.register("other", other_step, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="slot-release",
        version="1.0.0",
        runtime=RuntimeConfig(max_concurrency=1),
        steps=(
            StepDefinition(
                id="s_retry",
                type=StepType.FUNCTION,
                function="retrying",
                outputs=("ok",),
                retry_policy=RetryPolicy(max_attempts=2, initial_delay_seconds=0.2),
            ),
            StepDefinition(
                id="s_other",
                type=StepType.FUNCTION,
                function="other",
                outputs=("done",),
            ),
        ),
    )
    engine = ExecutionEngine(
        function_registry=funcs, max_concurrency=1, security_policy=_TEST_ALLOW_ALL
    )
    res = await engine.run(wf)
    assert res.status is RunStatus.SUCCEEDED
    assert other_ran_during_wait is True
    assert res.max_observed_concurrency == 1


@pytest.mark.integration
async def test_recovery_cannot_bypass_max_attempts(tmp_path: Path) -> None:
    db_path = tmp_path / "max_att_recovery.db"
    wf = _single_fn_wf(fn="op", policy=RetryPolicy(max_attempts=1))
    funcs = FunctionRegistry()
    funcs.register("op", lambda _inp: {"ok": True}, side_effect=SideEffectCategory.PURE)

    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        wf_ver = await p.workflows.register(wf)
        from agentruntime.core.context import InMemoryRunContext

        ctx = InMemoryRunContext(workflow=wf, workflow_version_id=wf_ver.id, run_id="run_cap")
        await p.create_run(
            workflow_version=wf_ver,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )
        await p.transition_run(
            run_id="run_cap",
            correlation_id=ctx.correlation_id,
            target=RunStatus.RUNNING,
            event_type=EventType.RUN_STARTED,
        )
        await p.mark_step_ready(
            run_id="run_cap",
            correlation_id=ctx.correlation_id,
            step_id="s1",
        )
        att = ctx.prepare_step_attempt("s1")
        await p.start_step_attempt(
            run_id="run_cap",
            correlation_id=ctx.correlation_id,
            step_id="s1",
            attempt=att,
        )

        # Now reopen and recover: attempt 1/1 is already consumed!
        engine = ExecutionEngine(
            function_registry=funcs, persistence=p, security_policy=_TEST_ALLOW_ALL
        )
        report = await engine.recover("run_cap")
        assert report.can_resume is False
        assert "s1" in report.blocked_unknown_steps
        assert report.decisions[0].action == "attempts_exhausted"


# ---------------------------------------------------------------------------
# Timeout & deadline tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_attempt_timeout_and_operation_deadline_enforcement(tmp_path: Path) -> None:
    db_path = tmp_path / "timeout.db"

    async def slow(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(5.0)
        return {"ok": True}

    funcs = FunctionRegistry()
    funcs.register("slow", slow, side_effect=SideEffectCategory.PURE)
    wf = _single_fn_wf(
        fn="slow",
        policy=RetryPolicy(
            max_attempts=3,
            initial_delay_seconds=0.05,
            attempt_timeout_seconds=0.05,
            operation_timeout_seconds=0.12,
        ),
    )

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.FAILED
        assert res.step_statuses["s1"] is StepStatus.FAILED
        assert len(res.attempts) <= 3


@pytest.mark.integration
async def test_non_idempotent_timeout_becomes_unknown_outcome(tmp_path: Path) -> None:
    db_path = tmp_path / "non_idem_timeout.db"

    async def slow_ext(_inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(5.0)
        return {"effect_id": "eff_1"}

    tools = ToolRegistry()
    tools.register("ext", slow_ext, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    wf = _single_tool_wf(
        tool="ext",
        policy=RetryPolicy(max_attempts=3, attempt_timeout_seconds=0.05),
    )

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            tool_registry=tools, persistence=SQLitePersistence(db), security_policy=_TEST_ALLOW_ALL
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.WAITING_RECONCILIATION
        assert res.step_statuses["s1"] is StepStatus.UNKNOWN_OUTCOME
        assert len(res.attempts) == 1


# ---------------------------------------------------------------------------
# Run-submission idempotency tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_run_submission_idempotency_dedup_conflict_and_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "sub_idem.db"
    calls = 0

    def work(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"ok": inp["x"] * 2}

    funcs = FunctionRegistry()
    funcs.register("op", work, side_effect=SideEffectCategory.PURE)
    wf = _single_fn_wf(fn="op")

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        r1 = await engine.run(wf, inputs={"x": 7}, idempotency_key="job-1")
        r2 = await engine.run(wf, inputs={"x": 7}, idempotency_key="job-1")
        assert r1.run_id == r2.run_id
        assert calls == 1
        assert r2.outputs["s1"]["ok"] == 14

        with pytest.raises(IdempotencyConflictError):
            await engine.run(wf, inputs={"x": 8}, idempotency_key="job-1")

    # Survives restart!
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        r3 = await engine.run(wf, inputs={"x": 7}, idempotency_key="job-1")
        assert r3.run_id == r1.run_id
        assert calls == 1


@pytest.mark.integration
async def test_run_submission_idempotency_concurrent_submissions(tmp_path: Path) -> None:
    db_path = tmp_path / "sub_idem_conc.db"
    wf = _single_fn_wf(fn="op")
    funcs = FunctionRegistry()
    funcs.register("op", lambda inp: {"ok": inp["v"]}, side_effect=SideEffectCategory.PURE)

    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        wf_ver = await p.workflows.register(wf)
        from agentruntime.core.context import InMemoryRunContext
        from agentruntime.models.common import sha256_hex

        fp = sha256_hex({"workflow_hash": wf_ver.definition_hash, "inputs": {"v": 42}})

        async def submit_one(rid: str) -> tuple[str, bool]:
            ctx = InMemoryRunContext(
                workflow=wf,
                workflow_version_id=wf_ver.id,
                initial_inputs={"v": 42},
                run_id=rid,
                emit_initial_event=False,
            )
            run_id, _evt, created = await p.submit_run_idempotent(
                namespace="ns",
                idempotency_key="race-key",
                request_fingerprint=fp,
                workflow_version=wf_ver,
                run_context=ctx.run_context,
                step_executions=ctx.step_executions,
            )
            return run_id, created

        results = await asyncio.gather(submit_one("r_a"), submit_one("r_b"), submit_one("r_c"))
        created_count = sum(1 for _rid, c in results if c)
        assert created_count == 1
        assert len({rid for rid, _c in results}) == 1


# ---------------------------------------------------------------------------
# External logical-operation idempotency tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_cooperative_idempotent_tool_single_effect_across_retry(tmp_path: Path) -> None:
    db_path = tmp_path / "ext_idem.db"
    fixture_store = tmp_path / "effects.jsonl"
    applied: dict[str, dict[str, Any]] = {}
    calls = 0

    def cooperative_tool(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        key = str(inp["idempotency_key"])
        if key not in applied:
            rec = {"effect_id": f"eff_{key}", "idempotency_key": key}
            applied[key] = rec
            with fixture_store.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
        if calls == 1:
            # Simulate transient network drop AFTER the external system applied the effect.
            raise CategorizedError(
                "connection dropped after apply",
                category=ErrorCategory.TRANSIENT_TRANSPORT,
            )
        return {"effect_id": applied[key]["effect_id"]}

    tools = ToolRegistry()
    tools.register("ext", cooperative_tool, side_effect=SideEffectCategory.IDEMPOTENT)
    wf = _single_tool_wf(
        tool="ext",
        policy=RetryPolicy(max_attempts=3, initial_delay_seconds=0.01),
    )

    async with SQLiteDatabase(db_path) as db:
        p = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools, persistence=p, security_policy=_TEST_ALLOW_ALL
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.SUCCEEDED
        assert calls == 2
        lines = [ln for ln in fixture_store.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 1
        # Stable logical operation ID across attempts.
        assert len({a.logical_operation_id for a in res.attempts}) == 1
        op_id = res.attempts[0].logical_operation_id
        ledger = await p.get_operation_ledger(op_id)
        assert ledger is not None
        assert ledger.dispatch_state == "succeeded"
        assert ledger.external_idempotency_key == op_id


# ---------------------------------------------------------------------------
# Reconciliation bound & status tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_reconcile_with_bounds_handles_unavailable_and_timeout() -> None:
    class _SlowAdapter:
        async def reconcile(
            self,
            *,
            run_id: str,
            step_id: str,
            logical_operation_id: str,
            handler_name: str,
        ) -> ReconciliationResult:
            await asyncio.sleep(5.0)
            return ReconciliationResult(status=ReconciliationStatus.NOT_APPLIED)

    res = await reconcile_with_bounds(
        _SlowAdapter(),
        run_id="r1",
        step_id="s1",
        logical_operation_id="op1",
        handler_name="h1",
        timeout_seconds=0.05,
        max_attempts=2,
    )
    assert res.status is ReconciliationStatus.UNAVAILABLE


# ---------------------------------------------------------------------------
# Cooperative cancellation tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_durable_cancellation_stops_downstream_steps(tmp_path: Path) -> None:
    db_path = tmp_path / "cancel.db"
    wf = WorkflowDefinition(
        name="cancel-wf",
        version="1.0.0",
        steps=(
            StepDefinition(id="s1", type=StepType.FUNCTION, function="f1", outputs=("a",)),
            StepDefinition(
                id="s2",
                type=StepType.FUNCTION,
                function="f2",
                depends_on=(StepDependency(step_id="s1"),),
                input_refs={"a": OutputRef(step_id="s1", output_key="a")},
                outputs=("b",),
            ),
        ),
    )
    f2_called = False
    engine_ref: dict[str, ExecutionEngine] = {}

    async def f1(_inp: dict[str, Any]) -> dict[str, Any]:
        assert "engine" in engine_ref
        # Persist durable cancellation request from inside s1 before s2 starts.
        await engine_ref["engine"].persistence.request_run_cancellation(  # type: ignore[union-attr]
            run_id="run_cancel",
            correlation_id="corr_cancel",
            reason="caller cancelled",
        )
        return {"a": 1}

    def f2(_inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal f2_called
        f2_called = True
        return {"b": 2}

    funcs = FunctionRegistry()
    funcs.register("f1", f1, side_effect=SideEffectCategory.PURE)
    funcs.register("f2", f2, side_effect=SideEffectCategory.PURE)

    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_TEST_ALLOW_ALL,
        )
        engine_ref["engine"] = engine
        res = await engine.run(wf, run_id="run_cancel")
        assert res.status is RunStatus.CANCELLED
        assert res.step_statuses["s1"] is StepStatus.SUCCEEDED
        assert res.step_statuses["s2"] is StepStatus.CANCELLED
        assert f2_called is False
        # Cannot resume cancelled run.
        with pytest.raises(RecoveryError, match="terminal"):
            await engine.resume("run_cancel")


def test_reliability_demos_script_runs_offline(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "examples/reliability_demos.py", "--work-dir", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["demo_a"]["status"] == "succeeded"
    assert summary["demo_a"]["attempts"] == 3
    assert summary["demo_b"]["external_effects"] == 1
    assert summary["demo_c"]["status"] == "waiting_reconciliation"
