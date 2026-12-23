"""Stage 9 tests: observability, OpenTelemetry tracing, metrics, privacy, and replay."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from agentruntime.core.engine import ExecutionEngine
from agentruntime.mcp import (
    MCPClient,
    MCPServerConfig,
    MCPToolTrustConfig,
    register_trusted_mcp_tool,
)
from agentruntime.models.execution import RunStatus
from agentruntime.models.model import TokenUsage
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    RetryPolicy,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.observability import (
    ExecutionInspector,
    RuntimeObservability,
    StructuredLogger,
    TelemetryConfig,
    TraceExporterKind,
    compute_persisted_metrics,
)
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.migrations import MIGRATIONS, get_schema_version
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.replay import (
    ReplayEngine,
    ReplayMode,
    ReplayVerificationStatus,
)
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

_REPO_ROOT = str(Path(__file__).resolve().parents[2])


class _BrokenSpanExporter(SpanExporter):
    """Simulates a failing telemetry exporter."""

    def __init__(self) -> None:
        self.attempts = 0

    def export(self, spans: Any) -> SpanExportResult:
        self.attempts += 1
        raise RuntimeError("Simulated telemetry backend outage: Bearer sk-secret-token-999")

    def shutdown(self) -> None:
        return None


def _allow_all_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="stage9-allow",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )


# ---------------------------------------------------------------------------
# 1. Execution inspection, pagination, filtering & privacy
# ---------------------------------------------------------------------------


async def test_execution_inspection_pagination_filtering_and_redaction(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = tmp_path / "inspect.db"
    funcs = FunctionRegistry()
    funcs.register("step_a", lambda a: {"token": "sk-secret-value-12345", "val": 10})
    funcs.register("step_b", lambda a: {"sum": 20})

    wf = WorkflowDefinition(
        name="inspect-wf",
        version="1.0.0",
        steps=(
            StepDefinition(id="a", type=StepType.FUNCTION, function="step_a", inputs={}),
            StepDefinition(
                id="b",
                type=StepType.FUNCTION,
                function="step_b",
                depends_on=(StepDependency(step_id="a"),),
                inputs={},
            ),
        ),
    )
    log_stream = io.StringIO()
    trace_file = tmp_path / "traces.jsonl"
    obs = RuntimeObservability(
        TelemetryConfig(
            enabled=True,
            trace_exporter=TraceExporterKind.LOCAL_JSON,
            export_path=str(trace_file),
            record_sensitive_payloads=False,
        ),
        log_stream=log_stream,
        extra_secrets=("sk-secret-value-12345",),
    )
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_allow_all_policy(),
            extra_secrets=("sk-secret-value-12345",),
            observability=obs,
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.SUCCEEDED

        # Read-only inspection succeeds even while ExecutionEngine owns the DB!
        detail = await ExecutionInspector.inspect_db_path(
            db_path, res.run_id, extra_secrets=("sk-secret-value-12345",)
        )
        assert detail.status is RunStatus.SUCCEEDED
        assert len(detail.steps) == 2
        step_a = next(s for s in detail.steps if s.step_id == "a")
        assert step_a.output is not None
        assert "sk-secret-value-12345" not in json.dumps(step_a.output)

        # Pagination & filtering.
        async with SQLiteDatabase(db_path, read_only=True) as ro_db:
            inspector = ExecutionInspector(SQLitePersistence(ro_db))
            page1 = await inspector.list_events(res.run_id, offset=0, limit=2)
            page2 = await inspector.list_events(res.run_id, offset=2, limit=2)
            assert len(page1.events) == 2
            assert page1.events[0].sequence == 1
            assert page2.events[0].sequence == 3
            step_b_events = await inspector.list_events(res.run_id, step_id="b")
            assert all(ev.step_id == "b" for ev in step_b_events.events)

    obs.shutdown()
    # Stdout must remain completely clean (MCP stdio safety).
    captured = capsys.readouterr()
    assert captured.out == ""
    assert trace_file.exists()
    lines = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
    assert any(span["name"] == "agentruntime.run" for span in lines)
    assert "sk-secret-value-12345" not in trace_file.read_text(encoding="utf-8")


async def test_structured_logger_redacts_secrets_and_avoids_stdout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream = io.StringIO()
    logger = StructuredLogger(
        level="INFO",
        json_output=True,
        stream=stream,
        extra_secrets=("super-secret-xyz",),
    )
    logger.emit(
        "tool_completed",
        run_id="run_1",
        step_id="s1",
        fields={"Authorization": "Bearer super-secret-xyz", "nested": {"api_key": "abc"}},
    )
    assert capsys.readouterr().out == ""
    payload = json.loads(stream.getvalue().strip())
    assert "super-secret-xyz" not in json.dumps(payload)


# ---------------------------------------------------------------------------
# 2. OpenTelemetry span hierarchy, failure isolation & crash/resume linking
# ---------------------------------------------------------------------------


async def test_opentelemetry_agent_spans_and_broken_exporter_isolation(tmp_path: Path) -> None:
    tools = ToolRegistry()
    calls = 0

    def local_echo(args: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"echo": args["msg"]}

    tools.register("local_echo", local_echo, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response([("c1", "local_echo", {"msg": "hi"})]),
                mock_final_response(
                    content="done",
                    usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
                ),
            ]
        ),
        default_model="mock-v1",
    )
    wf = WorkflowDefinition(
        name="otel-agent-wf",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                allowed_tools=("local_echo",),
                inputs={"task": "Echo hi"},
            ),
        ),
    )

    # First: InMemorySpanExporter captures full span hierarchy.
    obs = RuntimeObservability(
        TelemetryConfig(enabled=True, trace_exporter=TraceExporterKind.IN_MEMORY),
    )
    async with SQLiteDatabase(tmp_path / "otel.db") as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=SQLitePersistence(db),
            security_policy=_allow_all_policy(),
            observability=obs,
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.SUCCEEDED
    obs.force_flush()
    span_names = {s.name for s in obs.tracer.get_finished_spans()}
    assert {
        "agentruntime.run",
        "agentruntime.step",
        "agentruntime.model.request",
        "agentruntime.tool.authorize",
        "agentruntime.tool.dispatch",
    }.issubset(span_names)
    obs.shutdown()

    # Second: Broken exporter must NOT corrupt execution or repeat non-idempotent tool.
    broken = _BrokenSpanExporter()
    obs_broken = RuntimeObservability(
        TelemetryConfig(enabled=True, trace_exporter=TraceExporterKind.NONE),
        span_exporter=broken,
    )
    providers2 = ProviderRegistry()
    providers2.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response([("c1", "local_echo", {"msg": "hi"})]),
                mock_final_response(content="done"),
            ]
        ),
        default_model="mock-v1",
    )
    calls_before = calls
    async with SQLiteDatabase(tmp_path / "broken_otel.db") as db:
        engine2 = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers2,
            persistence=SQLitePersistence(db),
            security_policy=_allow_all_policy(),
            observability=obs_broken,
        )
        res2 = await engine2.run(wf)
        assert res2.status is RunStatus.SUCCEEDED
    assert calls - calls_before == 1
    assert broken.attempts >= 1


def test_crash_and_resume_trace_segment_linking(tmp_path: Path) -> None:
    db_path = tmp_path / "crash_trace.db"
    trace1 = tmp_path / "seg1.jsonl"
    trace2 = tmp_path / "seg2.jsonl"
    script = textwrap.dedent(
        f"""
        import asyncio, os
        from pathlib import Path
        from agentruntime.core.engine import ExecutionEngine
        from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
        from agentruntime.observability import (
            RuntimeObservability,
            TelemetryConfig,
            TraceExporterKind,
        )
        from agentruntime.persistence.database import SQLiteDatabase
        from agentruntime.persistence.repositories import SQLitePersistence
        from agentruntime.providers.mock import (
            MockModelProvider,
            mock_final_response,
            mock_tool_calls_response,
        )
        from agentruntime.providers.registry import ProviderRegistry
        from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
        from agentruntime.tools.registry import ToolRegistry

        def hook(b):
            if b == "after_tool_result":
                os._exit(55)

        async def main():
            tools = ToolRegistry()
            tools.register("ping", lambda a: {{"pong": True}})
            providers = ProviderRegistry()
            providers.register(
                "mock",
                MockModelProvider([
                    mock_tool_calls_response([("c1", "ping", {{}})]),
                    mock_final_response(content="ok"),
                ]),
                default_model="mock-v1",
            )
            policy = SecurityPolicy(
                policy_id="p", version="1.0.0",
                rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),),
            )
            wf = WorkflowDefinition(
                name="crash-trace-wf", version="1.0.0",
                steps=(
                    StepDefinition(
                        id="a1",
                        type=StepType.AGENT,
                        provider="mock",
                        allowed_tools=("ping",),
                        inputs={{"task": "p"}},
                    ),
                ),
            )
            obs = RuntimeObservability(
                TelemetryConfig(
                    enabled=True,
                    trace_exporter=TraceExporterKind.LOCAL_JSON,
                    export_path={str(trace1)!r},
                )
            )
            async with SQLiteDatabase(Path({str(db_path)!r})) as db:
                engine = ExecutionEngine(
                    tool_registry=tools, provider_registry=providers,
                    persistence=SQLitePersistence(db), security_policy=policy,
                    agent_fault_hook=hook, observability=obs,
                )
                await engine.run(wf)

        asyncio.run(main())
        """
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, env=dict(os.environ))
    assert proc.returncode == 55

    async def _resume() -> None:
        tools = ToolRegistry()
        tools.register("ping", lambda a: {"pong": True})
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    mock_tool_calls_response([("c1", "ping", {})]),
                    mock_final_response(content="recovered-ok"),
                ]
            ),
            default_model="mock-v1",
        )
        obs2 = RuntimeObservability(
            TelemetryConfig(
                enabled=True,
                trace_exporter=TraceExporterKind.LOCAL_JSON,
                export_path=str(trace2),
            )
        )
        async with SQLiteDatabase(db_path) as db:
            persistence = SQLitePersistence(db)
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=persistence,
                security_policy=_allow_all_policy(),
                observability=obs2,
            )
            interrupted = await engine.list_interrupted_runs()
            assert len(interrupted) == 1
            resumed = await engine.resume(interrupted[0])
            assert resumed.status is RunStatus.SUCCEEDED
            segments = await persistence.list_trace_segments(interrupted[0])
            assert len(segments) == 2
            assert segments[0]["is_resumed"] is False
            assert segments[1]["is_resumed"] is True
        obs2.shutdown()

        seg2_spans = [json.loads(line) for line in trace2.read_text(encoding="utf-8").splitlines()]
        rec_span = next(s for s in seg2_spans if s["name"] == "agentruntime.recovery")
        assert len(rec_span["links"]) == 1
        assert rec_span["links"][0]["trace_id"] == segments[0]["trace_id"]

    import asyncio

    asyncio.run(_resume())


# ---------------------------------------------------------------------------
# 3. Metrics reconciliation with persisted records
# ---------------------------------------------------------------------------


async def test_persisted_metrics_reconciliation_and_token_usage(tmp_path: Path) -> None:
    db_path = tmp_path / "metrics.db"
    tools = ToolRegistry()
    tools.register("noop", lambda a: {"ok": True})
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response(
                    [("c1", "noop", {})],
                    usage=TokenUsage(input_tokens=12, output_tokens=8, total_tokens=20),
                ),
                mock_final_response(content="two", usage=None),  # unknown usage
            ]
        ),
        default_model="mock-v1",
    )
    wf = WorkflowDefinition(
        name="metrics-wf",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="agent_1",
                type=StepType.AGENT,
                provider="mock",
                inputs={"task": "go"},
            ),
        ),
    )
    async with SQLiteDatabase(db_path) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=_allow_all_policy(),
        )
        r1 = await engine.run(wf)
        assert r1.status is RunStatus.SUCCEEDED

        summary = await compute_persisted_metrics(persistence)
        assert summary.runs_created == 1
        assert summary.terminal_runs == 1
        assert summary.successful_runs == 1
        assert summary.completion_rate == 1.0
        assert summary.model_dispatch_attempts == 2
        assert summary.logical_model_decisions == 2
        assert summary.reported_total_tokens == 20
        assert summary.unknown_token_usage_calls == 1


# ---------------------------------------------------------------------------
# 4. Side-effect-free ReplayEngine & consistency verification
# ---------------------------------------------------------------------------


async def test_replay_mcp_and_agent_workflow_zero_side_effects(tmp_path: Path) -> None:
    db_path = tmp_path / "replay_mcp.db"
    store_path = tmp_path / "replay_store.json"
    cfg = MCPServerConfig(
        server_id="local_fixture",
        command=sys.executable,
        args=("-m", "examples.mcp_fixture_server"),
        cwd=_REPO_ROOT,
        allowed_tools=("idempotent_write",),
        extra_env={"MCP_FIXTURE_STORE": str(store_path)},
    )
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        idem = next(t for t in disc.tools if t.remote_name == "idempotent_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=idem,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="idempotent_write",
                side_effect=SideEffectCategory.IDEMPOTENT,
                supports_idempotency_key=True,
            ),
        )
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    mock_tool_calls_response(
                        [
                            (
                                "c1",
                                "mcp.local_fixture.idempotent_write",
                                {"target": "doc", "value": "replay-v1"},
                            )
                        ]
                    ),
                    mock_final_response(structured_output={"saved": True}),
                ]
            ),
            default_model="mock-v1",
        )
        wf = WorkflowDefinition(
            name="replay-mcp-wf",
            version="1.0.0",
            budget=ExecutionBudget(max_model_calls=4, max_tool_calls=4, max_agent_iterations=4),
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("mcp.local_fixture.idempotent_write",),
                    inputs={"task": "Save via MCP."},
                ),
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=SQLitePersistence(db),
                security_policy=_allow_all_policy(),
            )
            res = await engine.run(wf)
            assert res.status is RunStatus.SUCCEEDED

            # Snapshot external fixture store & DB stat before replay.
            store_before = store_path.read_text(encoding="utf-8")
            db_mtime_before = db_path.stat().st_mtime_ns

            # Replay while ExecutionEngine STILL owns the DB (read-only)!
            replay_engine = ReplayEngine(db_path=db_path)
            report = await replay_engine.replay(res.run_id, mode=ReplayMode.FULL_RECORDED)

            assert report.verification_status is ReplayVerificationStatus.VERIFIED
            assert report.state_matches is True
            assert report.live_model_calls == 0
            assert report.live_tool_calls == 0
            assert report.mcp_connections == 0
            assert report.recorded_model_calls == 2
            assert report.recorded_tool_calls == 1
            assert report.final_status is RunStatus.SUCCEEDED
            assert report.final_outputs["agent_1"] == {"saved": True}
            assert store_path.read_text(encoding="utf-8") == store_before
            assert db_path.stat().st_mtime_ns == db_mtime_before


async def test_replay_detects_inconsistent_missing_corrupted_and_unsupported_records(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "corrupt_replay.db"
    funcs = FunctionRegistry()
    funcs.register("f1", lambda a: {"x": 1}, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="det-replay-wf",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.FUNCTION,
                function="f1",
                retry_policy=RetryPolicy(max_attempts=2),
                inputs={},
            ),
        ),
    )
    async with SQLiteDatabase(db_path) as db:
        engine = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_allow_all_policy(),
        )
        res = await engine.run(wf)
        assert res.status is RunStatus.SUCCEEDED

    # 1. Missing output payload -> INCOMPLETE in FULL_RECORDED, VERIFIED in METADATA_ONLY.
    db_missing = tmp_path / "missing_out.db"
    db_missing.write_bytes(db_path.read_bytes())
    async with SQLiteDatabase(db_missing) as db, db.transaction() as conn:
        await conn.execute(
            "UPDATE step_runs SET output_json = NULL WHERE run_id = ?",
            (res.run_id,),
        )
    r_full = await ReplayEngine(db_path=db_missing).replay(
        res.run_id, mode=ReplayMode.FULL_RECORDED
    )
    assert r_full.verification_status is ReplayVerificationStatus.INCOMPLETE
    assert "step_output:s1" in r_full.missing_records
    r_meta = await ReplayEngine(db_path=db_missing).replay(
        res.run_id, mode=ReplayMode.METADATA_ONLY
    )
    assert r_meta.verification_status is ReplayVerificationStatus.VERIFIED

    # 2. Corrupted checkpoint -> INCONSISTENT.
    db_corrupt = tmp_path / "corrupt_cp.db"
    db_corrupt.write_bytes(db_path.read_bytes())
    async with SQLiteDatabase(db_corrupt) as db, db.transaction() as conn:
        await conn.execute(
            "UPDATE checkpoints SET checksum = ? WHERE run_id = ?",
            ("0" * 64, res.run_id),
        )
    r_corrupt = await ReplayEngine(db_path=db_corrupt).replay(res.run_id)
    assert r_corrupt.verification_status is ReplayVerificationStatus.INCONSISTENT
    assert r_corrupt.state_matches is False

    # 3. Sequence gap -> INCONSISTENT.
    db_gap = tmp_path / "gap.db"
    db_gap.write_bytes(db_path.read_bytes())
    async with SQLiteDatabase(db_gap) as db, db.transaction() as conn:
        await conn.execute(
            "DELETE FROM execution_events WHERE run_id = ? AND sequence = 3",
            (res.run_id,),
        )
    r_gap = await ReplayEngine(db_path=db_gap).replay(res.run_id)
    assert r_gap.verification_status is ReplayVerificationStatus.INCONSISTENT

    # 4. Unsupported event schema version -> UNSUPPORTED_RECORD_VERSION.
    db_ver = tmp_path / "bad_ver.db"
    db_ver.write_bytes(db_path.read_bytes())
    async with SQLiteDatabase(db_ver) as db, db.transaction() as conn:
        await conn.execute(
            "UPDATE execution_events SET schema_version = 99 WHERE run_id = ?",
            (res.run_id,),
        )
    r_ver = await ReplayEngine(db_path=db_ver).replay(res.run_id)
    assert r_ver.verification_status is ReplayVerificationStatus.UNSUPPORTED_RECORD_VERSION

    # 5. Unknown run -> REPLAY_UNAVAILABLE.
    r_none = await ReplayEngine(db_path=db_path).replay("run_does_not_exist")
    assert r_none.verification_status is ReplayVerificationStatus.REPLAY_UNAVAILABLE


async def test_v006_to_v007_migration_preserves_integrity(tmp_path: Path) -> None:
    db_path = tmp_path / "v6_to_v7.db"
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:6]) as db:
        assert await get_schema_version(db.connection) == 6
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS) as db:
        assert await get_schema_version(db.connection) == 7
        report = await db.verify_integrity()
        assert report.ok is True
