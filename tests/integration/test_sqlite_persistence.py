"""Stage 3 integration tests for durable SQLite persistence and event store.

Covers all 30 required test scenarios using isolated temporary databases and
child subprocesses (never touching any development database).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentruntime.core.context import InMemoryRunContext
from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import (
    CheckpointIntegrityError,
    DatabaseOwnershipError,
    MigrationError,
    PersistenceError,
)
from agentruntime.models.events import EventType
from agentruntime.models.execution import RunStatus, StepAttempt, StepStatus
from agentruntime.models.workflow import (
    OutputRef,
    RuntimeConfig,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence import (
    LATEST_SCHEMA_VERSION,
    MIGRATIONS,
    Migration,
    SQLiteDatabase,
    SQLitePersistence,
    get_applied_migrations,
    get_schema_version,
)
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry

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
    name: str = "stage3-test",
    version: str = "1.0.0",
    max_concurrency: int = 4,
) -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version=version,
        runtime=RuntimeConfig(max_concurrency=max_concurrency),
        steps=steps,
    )


def _run_python(code: str, *, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.mark.integration
async def test_01_new_database_initialization(tmp_path: Path) -> None:
    db_path = tmp_path / "new.db"
    async with SQLiteDatabase(db_path) as db:
        applied = await get_applied_migrations(db.connection)
        assert LATEST_SCHEMA_VERSION in applied
        assert await get_schema_version(db.connection) == LATEST_SCHEMA_VERSION
        tables = await db.fetch_all(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name ASC"
        )
        names = {str(r["name"]) for r in tables}
        expected = {
            "schema_migrations",
            "workflow_versions",
            "runs",
            "step_runs",
            "step_attempts",
            "execution_events",
            "checkpoints",
        }
        assert expected.issubset(names)


@pytest.mark.integration
async def test_02_idempotent_database_initialization(tmp_path: Path) -> None:
    db_path = tmp_path / "idem.db"
    db1 = SQLiteDatabase(db_path)
    first = await db1.open()
    assert first == [1, 2, 3, 4, 5, 6, 7]
    await db1.close()

    db2 = SQLiteDatabase(db_path)
    second = await db2.open()
    assert second == []
    await db2.close()


@pytest.mark.integration
async def test_03_sqlite_configuration_verification(tmp_path: Path) -> None:
    db_path = tmp_path / "pragmas.db"
    async with SQLiteDatabase(db_path) as db:
        settings = await db.get_effective_settings()
        assert str(settings["journal_mode"]).lower() == "wal"
        assert settings["synchronous"] == 2  # FULL
        assert settings["foreign_keys"] == 1
        assert settings["busy_timeout"] == 5000


@pytest.mark.integration
async def test_04_workflow_registration_and_retrieval(tmp_path: Path) -> None:
    db_path = tmp_path / "wf.db"
    wf = _wf(_fn_step("s1", "noop", outputs=("ok",)))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        reg = await persistence.workflows.register(wf)
        fetched = await persistence.workflows.get(reg.id)
        assert fetched is not None
        assert fetched.id == reg.id
        assert fetched.definition_hash == wf.definition_hash()
        assert fetched.definition.canonical_json() == wf.canonical_json()


@pytest.mark.integration
async def test_05_immutable_workflow_version_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "wf_immut.db"
    wf_v1 = _wf(_fn_step("s1", "fn_a", outputs=("ok",)), version="1.0.0")
    wf_v1_mod = _wf(_fn_step("s1", "fn_b", outputs=("ok",)), version="1.0.0")
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        reg1 = await persistence.workflows.register(wf_v1)
        reg1_again = await persistence.workflows.register(wf_v1)
        reg2 = await persistence.workflows.register(wf_v1_mod)
        assert reg1.id == reg1_again.id
        assert reg1.id != reg2.id
        assert reg1.definition_hash != reg2.definition_hash


@pytest.mark.integration
async def test_06_07_08_09_run_step_attempt_and_output_round_trip(tmp_path: Path) -> None:
    db_path = tmp_path / "roundtrip.db"
    complex_payload = {
        "numbers": [1, 2, 3.5],
        "nested": {"flag": True, "label": "café", "empty": None},
    }

    funcs = FunctionRegistry()
    funcs.register("produce", lambda _inp: complex_payload)

    wf = _wf(_fn_step("produce", "produce", outputs=("numbers", "nested")))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs, persistence=persistence, security_policy=_TEST_ALLOW_ALL
        )
        result = await engine.run(wf, inputs={"source": "unit"})
        assert result.status is RunStatus.SUCCEEDED

        inspection = await persistence.inspect_run(result.run_id)
        assert inspection.run.context.status is RunStatus.SUCCEEDED
        assert inspection.run.context.inputs == {"source": "unit"}
        assert inspection.run.started_at is not None
        assert inspection.run.finished_at is not None
        assert len(inspection.steps) == 1
        assert inspection.steps[0].execution.status is StepStatus.SUCCEEDED
        assert inspection.steps[0].output == complex_payload
        assert len(inspection.attempts) == 1
        assert inspection.attempts[0].attempt_number == 1
        assert inspection.attempts[0].status is StepStatus.SUCCEEDED
        assert (
            inspection.attempts[0].logical_operation_id
            == inspection.steps[0].execution.logical_operation_id
        )


@pytest.mark.integration
async def test_10_atomic_state_transition_and_event_insertion(tmp_path: Path) -> None:
    db_path = tmp_path / "atomic.db"
    funcs = FunctionRegistry()
    funcs.register("ok", lambda _inp: {"v": 42})
    wf = _wf(_fn_step("s1", "ok", outputs=("v",)))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs, persistence=persistence, security_policy=_TEST_ALLOW_ALL
        )
        result = await engine.run(wf)

        events = await persistence.events.list_events(result.run_id)
        assert [e.sequence for e in events] == list(range(1, len(events) + 1))
        assert events[0].event_type is EventType.RUN_CREATED
        assert events[-1].event_type is EventType.RUN_COMPLETED
        assert all(e.schema_version == 1 for e in events)
        assert len({e.correlation_id for e in events}) == 1


@pytest.mark.integration
async def test_11_12_injected_failure_rolls_back_state_and_event(tmp_path: Path) -> None:
    db_path = tmp_path / "rollback.db"
    wf = _wf(_fn_step("s1", "ok", outputs=("v",)))

    def fail_on_run_started(event_type: EventType) -> None:
        if event_type is EventType.RUN_STARTED:
            raise RuntimeError("injected failure between state and event")

    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db, _before_event_hook=fail_on_run_started)
        wfv = await persistence.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            emit_initial_event=False,
        )
        await persistence.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )

        with pytest.raises(RuntimeError, match="injected failure"):
            await persistence.transition_run(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                target=RunStatus.RUNNING,
                event_type=EventType.RUN_STARTED,
            )

        # Both run status update AND event insert must have rolled back.
        run_rec = await persistence.runs.get(ctx.run_id)
        assert run_rec is not None
        assert run_rec.context.status is RunStatus.PENDING
        assert run_rec.started_at is None
        events = await persistence.events.list_events(ctx.run_id)
        assert [e.event_type for e in events] == [EventType.RUN_CREATED]
        assert await persistence.checkpoints.list_for_run(ctx.run_id) == []


@pytest.mark.integration
async def test_13_duplicate_event_sequence_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "dup_evt.db"
    wf = _wf(_fn_step("s1", "ok"))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        wfv = await persistence.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            emit_initial_event=False,
        )
        await persistence.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )

        with pytest.raises(PersistenceError, match="Duplicate"):
            await persistence.events.append(
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                event_type=EventType.RUN_STARTED,
                sequence=1,
            )


@pytest.mark.integration
async def test_14_concurrent_step_completion_event_ordering(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent_events.db"

    async def work(inp: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(0.01)
        return {"idx": inp["idx"]}

    funcs = FunctionRegistry()
    funcs.register("work", work)

    steps = tuple(_fn_step(f"p{i}", "work", inputs={"idx": i}, outputs=("idx",)) for i in range(8))
    wf = _wf(*steps, max_concurrency=4)
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=persistence,
            max_concurrency=4,
            security_policy=_TEST_ALLOW_ALL,
        )
        result = await engine.run(wf)
        assert result.status is RunStatus.SUCCEEDED
        assert result.max_observed_concurrency >= 2

        events = await persistence.events.list_events(result.run_id)
        seqs = [e.sequence for e in events]
        assert seqs == list(range(1, len(events) + 1))
        completed = [e.step_id for e in events if e.event_type is EventType.STEP_COMPLETED]
        assert sorted(completed) == sorted(f"p{i}" for i in range(8))


@pytest.mark.integration
async def test_15_16_17_checkpoint_round_trip_checksum_and_consistency(tmp_path: Path) -> None:
    db_path = tmp_path / "cp.db"
    funcs = FunctionRegistry()
    funcs.register("step_fn", lambda _inp: {"answer": 7})
    wf = _wf(_fn_step("s1", "step_fn", outputs=("answer",)))

    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=funcs, persistence=persistence, security_policy=_TEST_ALLOW_ALL
        )
        result = await engine.run(wf)

        cp = await persistence.checkpoints.get_latest(result.run_id)
        assert cp is not None
        assert cp.run_status is RunStatus.SUCCEEDED
        assert cp.state_snapshot["outputs"] == {"s1": {"answer": 7}}
        await persistence.checkpoints.verify_consistency(result.run_id, cp)

        # Corrupt the persisted snapshot JSON without updating checksum.
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE checkpoints SET state_snapshot_json = ? WHERE checkpoint_id = ?",
                (json.dumps({"tampered": True}), cp.checkpoint_id),
            )
        with pytest.raises(CheckpointIntegrityError):
            await persistence.checkpoints.get(cp.checkpoint_id)


@pytest.mark.integration
async def test_18_foreign_key_constraint_enforcement(tmp_path: Path) -> None:
    db_path = tmp_path / "fk.db"
    async with SQLiteDatabase(db_path) as db:
        with pytest.raises(PersistenceError):
            async with db.transaction() as conn:
                await conn.execute(
                    """
                    INSERT INTO runs (
                        run_id, workflow_version_id, status, inputs_json,
                        correlation_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "run_bad",
                        "wfv_missing",
                        "pending",
                        "{}",
                        "corr_1",
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )


@pytest.mark.integration
async def test_19_duplicate_logical_step_prevention(tmp_path: Path) -> None:
    db_path = tmp_path / "dup_step.db"
    wf = _wf(_fn_step("s1", "ok"))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        wfv = await persistence.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            emit_initial_event=False,
        )
        await persistence.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )
        existing = ctx.step_executions["s1"]
        with pytest.raises(PersistenceError):
            async with db.transaction() as conn:
                await conn.execute(
                    """
                    INSERT INTO step_runs (
                        step_run_id, run_id, step_id, logical_operation_id,
                        status, attempt_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "sr_dup",
                        ctx.run_id,
                        "s1",
                        "op_dup",
                        "pending",
                        0,
                        existing.created_at.isoformat(),
                        existing.updated_at.isoformat(),
                    ),
                )


@pytest.mark.integration
async def test_20_duplicate_attempt_number_prevention(tmp_path: Path) -> None:
    db_path = tmp_path / "dup_attempt.db"
    wf = _wf(_fn_step("s1", "ok"))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        wfv = await persistence.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            emit_initial_event=False,
        )
        await persistence.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )
        await persistence.mark_step_ready(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="s1",
        )
        att1 = ctx.prepare_step_attempt("s1")
        await persistence.start_step_attempt(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="s1",
            attempt=att1,
        )
        dup = StepAttempt(
            attempt_id="att_duplicate_num",
            step_run_id=att1.step_run_id,
            run_id=ctx.run_id,
            step_id="s1",
            logical_operation_id=att1.logical_operation_id,
            attempt_number=1,
            status=StepStatus.RUNNING,
            started_at=att1.started_at,
        )
        with pytest.raises(PersistenceError):
            async with db.transaction() as conn:
                await conn.execute(
                    """
                    INSERT INTO step_attempts (
                        attempt_id, step_run_id, run_id, step_id,
                        logical_operation_id, attempt_number, status, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dup.attempt_id,
                        dup.step_run_id,
                        dup.run_id,
                        dup.step_id,
                        dup.logical_operation_id,
                        dup.attempt_number,
                        dup.status.value,
                        dup.started_at.isoformat(),
                    ),
                )


@pytest.mark.integration
def test_21_reopen_completed_run_after_process_exit(tmp_path: Path) -> None:
    db_path = tmp_path / "restart_done.db"
    run_script = f"""
import asyncio
from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry

async def main():
    funcs = FunctionRegistry()
    funcs.register("double", lambda inp: {{"result": inp["n"] * 2}})
    wf = WorkflowDefinition(
        name="persist-demo",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.FUNCTION,
                function="double",
                outputs=("result",),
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
        res = await engine.run(wf, inputs={{"n": 21}})
        print(res.run_id)

asyncio.run(main())
"""
    proc1 = _run_python(run_script)
    assert proc1.returncode == 0, proc1.stderr
    run_id = proc1.stdout.strip().splitlines()[-1]

    inspect_script = f"""
import asyncio, json
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence

async def main():
    async with SQLiteDatabase({str(db_path)!r}, read_only=True) as db:
        p = SQLitePersistence(db)
        info = await p.inspect_run({run_id!r})
        report = await db.verify_integrity()
        print(json.dumps({{
            "status": info.run.context.status.value,
            "output": info.steps[0].output,
            "event_count": len(info.events),
            "integrity_ok": report.ok,
        }}))

asyncio.run(main())
"""
    proc2 = _run_python(inspect_script)
    assert proc2.returncode == 0, proc2.stderr
    payload = json.loads(proc2.stdout.strip().splitlines()[-1])
    assert payload == {
        "status": "succeeded",
        "output": {"result": 42},
        "event_count": 7,
        "integrity_ok": True,
    }


@pytest.mark.integration
async def test_22_reopen_interrupted_run_does_not_auto_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "interrupted.db"
    wf = _wf(_fn_step("s1", "side_effect", outputs=("ok",)))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        wfv = await persistence.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            emit_initial_event=False,
        )
        await persistence.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )
        await persistence.transition_run(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            target=RunStatus.RUNNING,
            event_type=EventType.RUN_STARTED,
        )
        await persistence.mark_step_ready(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="s1",
        )
        attempt = ctx.prepare_step_attempt("s1")
        await persistence.start_step_attempt(
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
            step_id="s1",
            attempt=attempt,
        )
        run_id = ctx.run_id

    # Reopen in read-only mode — interrupted run must remain RUNNING without re-execution.
    async with SQLiteDatabase(db_path, read_only=True) as db:
        persistence = SQLitePersistence(db)
        info = await persistence.inspect_run(run_id)
        assert info.run.context.status is RunStatus.RUNNING
        assert info.steps[0].execution.status is StepStatus.RUNNING
        assert info.attempts[0].status is StepStatus.RUNNING
        assert info.attempts[0].finished_at is None


@pytest.mark.integration
async def test_23_24_competing_executor_rejected_and_released_on_close(tmp_path: Path) -> None:
    db_path = tmp_path / "lock.db"
    db = SQLiteDatabase(db_path)
    await db.open()
    try:
        competing = _run_python(
            f"""
import asyncio
from agentruntime.exceptions import DatabaseOwnershipError
from agentruntime.persistence import SQLiteDatabase

async def main():
    db2 = SQLiteDatabase({str(db_path)!r})
    try:
        await db2.open()
    except DatabaseOwnershipError:
        print("REJECTED")
        return
    raise SystemExit("ERROR: competing executor acquired lock")

asyncio.run(main())
"""
        )
        assert competing.returncode == 0, competing.stderr
        assert "REJECTED" in competing.stdout
    finally:
        await db.close()

    # After clean shutdown, another database instance can acquire ownership.
    async with SQLiteDatabase(db_path) as db_after:
        assert db_after.is_open


@pytest.mark.integration
async def test_25_lock_recovery_after_subprocess_termination(tmp_path: Path) -> None:
    db_path = tmp_path / "crash_lock.db"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import time; "
                "from agentruntime.persistence.ownership import DatabaseOwnerLock; "
                f"lock = DatabaseOwnerLock({str(db_path)!r}); "
                "lock.acquire(); "
                "print('LOCKED', flush=True); "
                "time.sleep(60)"
            ),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line == "LOCKED"
        with pytest.raises(DatabaseOwnershipError):
            db = SQLiteDatabase(db_path)
            await db.open()
    finally:
        proc.kill()
        proc.wait(timeout=5.0)

    # OS must release the lock after forced termination.
    async with SQLiteDatabase(db_path) as db_recovered:
        report = await db_recovered.verify_integrity()
        assert report.ok


@pytest.mark.integration
async def test_26_migration_version_tracking_and_future_version_rejection(tmp_path: Path) -> None:
    db_path = tmp_path / "mig_track.db"
    async with SQLiteDatabase(db_path) as db:
        applied = await get_applied_migrations(db.connection)
        assert 1 in applied
        assert applied[1][0] == MIGRATIONS[0].name
        assert applied[1][1] == MIGRATIONS[0].checksum
        # Insert a fake future version.
        await db.connection.execute(
            "INSERT INTO schema_migrations (version, name, checksum, applied_at) "
            "VALUES (?, ?, ?, ?)",
            (999, "future_schema", "0" * 64, "2026-01-01T00:00:00+00:00"),
        )

    with pytest.raises(MigrationError, match="newer"):
        async with SQLiteDatabase(db_path):
            pass


@pytest.mark.integration
async def test_27_migration_failure_rolls_back_cleanly(tmp_path: Path) -> None:
    db_path = tmp_path / "mig_fail.db"
    bad_migration = Migration(
        version=2,
        name="broken_migration",
        sql=("CREATE TABLE temp_partial (id INTEGER PRIMARY KEY);\nTHIS IS NOT VALID SQL;\n"),
    )
    with pytest.raises(MigrationError):
        async with SQLiteDatabase(db_path, migrations=(MIGRATIONS[0], bad_migration)):
            pass

    async with SQLiteDatabase(db_path, migrations=(MIGRATIONS[0],)) as db:
        assert await get_schema_version(db.connection) == 1
        rows = await db.fetch_all(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'temp_partial'"
        )
        assert rows == []


@pytest.mark.integration
async def test_28_transaction_cancellation_rolls_back_cleanly(tmp_path: Path) -> None:
    db_path = tmp_path / "tx_cancel.db"
    wf = _wf(_fn_step("s1", "ok"))
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        wfv = await persistence.workflows.register(wf)
        ctx = InMemoryRunContext(
            workflow=wf,
            workflow_version_id=wfv.id,
            emit_initial_event=False,
        )
        await persistence.create_run(
            workflow_version=wfv,
            run_context=ctx.run_context,
            step_executions=ctx.step_executions,
        )

        with pytest.raises(asyncio.CancelledError):
            async with db.transaction() as conn:
                await conn.execute(
                    "UPDATE runs SET status = ? WHERE run_id = ?",
                    (RunStatus.RUNNING.value, ctx.run_id),
                )
                raise asyncio.CancelledError

        assert db.last_uncertain_commit is False
        rec = await persistence.runs.get(ctx.run_id)
        assert rec is not None
        assert rec.context.status is RunStatus.PENDING


@pytest.mark.integration
async def test_29_database_integrity_verification(tmp_path: Path) -> None:
    db_path = tmp_path / "integrity.db"
    async with SQLiteDatabase(db_path) as db:
        report = await db.verify_integrity()
        assert report.ok is True
        assert report.integrity_messages == ("ok",)
        assert report.foreign_key_violations == ()


@pytest.mark.integration
async def test_30_persistent_failure_propagation_matches_in_memory(tmp_path: Path) -> None:
    def load(_inp: dict[str, Any]) -> dict[str, Any]:
        return {"values": [1, 2, 3]}

    def fail_branch(_inp: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("branch boom")

    def ok_branch(inp: dict[str, Any]) -> dict[str, Any]:
        return {"total": sum(inp["values"])}

    def merge(inp: dict[str, Any]) -> dict[str, Any]:
        return {"merged": inp["total"]}

    funcs = FunctionRegistry()
    funcs.register("load", load)
    funcs.register("fail_branch", fail_branch)
    funcs.register("ok_branch", ok_branch)
    funcs.register("merge", merge)

    wf = _wf(
        _fn_step("load", "load", outputs=("values",)),
        _fn_step(
            "bad",
            "fail_branch",
            depends_on=(StepDependency(step_id="load", required_output="values"),),
            input_refs={"values": OutputRef(step_id="load", output_key="values")},
        ),
        _fn_step(
            "good",
            "ok_branch",
            depends_on=(StepDependency(step_id="load", required_output="values"),),
            input_refs={"values": OutputRef(step_id="load", output_key="values")},
            outputs=("total",),
        ),
        _fn_step(
            "merge",
            "merge",
            depends_on=(
                StepDependency(step_id="bad"),
                StepDependency(step_id="good", required_output="total"),
            ),
            input_refs={"total": OutputRef(step_id="good", output_key="total")},
            outputs=("merged",),
        ),
    )

    mem_res = await ExecutionEngine(function_registry=funcs, security_policy=_TEST_ALLOW_ALL).run(
        wf
    )

    db_path = tmp_path / "fail_prop.db"
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        db_res = await ExecutionEngine(
            function_registry=funcs, persistence=persistence, security_policy=_TEST_ALLOW_ALL
        ).run(wf)
        info = await persistence.inspect_run(db_res.run_id)

    assert db_res.status is mem_res.status is RunStatus.FAILED
    assert dict(db_res.step_statuses) == dict(mem_res.step_statuses)
    assert dict(db_res.step_statuses) == {
        "load": StepStatus.SUCCEEDED,
        "bad": StepStatus.FAILED,
        "good": StepStatus.SUCCEEDED,
        "merge": StepStatus.SKIPPED,
    }
    assert dict(db_res.outputs["good"]) == {"total": 6}
    assert info.run.error_code == "HANDLER_EXCEPTION"
