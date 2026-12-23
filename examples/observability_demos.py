"""Stage 9 reference demonstrations (Demos A-E) and performance benchmarks."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any

import psutil
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from agentruntime.core.engine import ExecutionEngine
from agentruntime.mcp import (
    MCPClient,
    MCPServerConfig,
    MCPToolTrustConfig,
    register_trusted_mcp_tool,
)
from agentruntime.models.model import TokenUsage
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    StepDefinition,
    StepType,
    WorkflowDefinition,
)
from agentruntime.observability import (
    RuntimeObservability,
    TelemetryConfig,
    TraceExporterKind,
    compute_persisted_metrics,
)
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.replay import ReplayEngine, ReplayMode
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

_REPO_ROOT = str(Path(__file__).resolve().parents[1])


def _allow_all() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="demo-allow",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )


class _BrokenExporter(SpanExporter):
    def __init__(self) -> None:
        self.failures = 0

    def export(self, spans: Any) -> SpanExportResult:
        self.failures += 1
        raise RuntimeError("Simulated exporter failure")

    def shutdown(self) -> None:
        return None


async def demo_a_observable_agent_and_mcp(tmp: Path) -> None:
    print("\n=== Demo A: Observable Agent + Local & MCP Execution ===")
    trace_path = tmp / "demo_a_traces.jsonl"
    db_path = tmp / "demo_a.db"
    store_path = tmp / "demo_a_mcp_store.json"

    obs = RuntimeObservability(
        TelemetryConfig(
            enabled=True,
            trace_exporter=TraceExporterKind.LOCAL_JSON,
            export_path=str(trace_path),
        )
    )
    cfg = MCPServerConfig(
        server_id="local_fixture",
        command=sys.executable,
        args=("-m", "examples.mcp_fixture_server"),
        cwd=_REPO_ROOT,
        allowed_tools=("read_sample",),
        extra_env={"MCP_FIXTURE_STORE": str(store_path)},
    )
    async with MCPClient(cfg, observability=obs) as client:
        disc = await client.discover_tools()
        read_sample = next(t for t in disc.tools if t.remote_name == "read_sample")
        tools = ToolRegistry()
        tools.register(
            "local_tag", lambda a: {"tag": a["tag"]}, side_effect=SideEffectCategory.PURE
        )
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=read_sample,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="read_sample",
                side_effect=SideEffectCategory.READ_ONLY,
            ),
        )
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    mock_tool_calls_response([("c1", "local_tag", {"tag": "alpha"})]),
                    mock_tool_calls_response(
                        [("c2", "mcp.local_fixture.read_sample", {"sample_id": "s-9"})]
                    ),
                    mock_final_response(
                        structured_output={"tag": "alpha", "sample_id": "s-9"},
                        usage=TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30),
                    ),
                ]
            ),
            default_model="mock-v1",
        )
        wf = WorkflowDefinition(
            name="demo-a-wf",
            version="1.0.0",
            budget=ExecutionBudget(max_model_calls=5, max_tool_calls=5, max_agent_iterations=5),
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("local_tag", "mcp.local_fixture.read_sample"),
                    inputs={"task": "Tag and read sample."},
                ),
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=SQLitePersistence(db),
                security_policy=_allow_all(),
                observability=obs,
            )
            res = await engine.run(wf)
    obs.shutdown()
    spans = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    print(f"Run {res.run_id} status={res.status.value} spans_exported={len(spans)}")
    print("Span names:", [s["name"] for s in spans])


async def demo_b_and_c_and_d_and_e(tmp: Path) -> None:
    print("\n=== Demo B: Observable Subprocess Crash & Resume ===")
    db_b = tmp / "demo_b.db"
    t1 = tmp / "demo_b_seg1.jsonl"
    t2 = tmp / "demo_b_seg2.jsonl"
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
                os._exit(42)

        async def main():
            tools = ToolRegistry()
            tools.register("ping", lambda a: {{"pong": True}})
            providers = ProviderRegistry()
            providers.register("mock", MockModelProvider([
                mock_tool_calls_response([("c1", "ping", {{}})]),
                mock_final_response(content="done"),
            ]), default_model="mock-v1")
            policy = SecurityPolicy(
                policy_id="p",
                version="1.0.0",
                rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),),
            )
            wf = WorkflowDefinition(name="demo-b-wf", version="1.0.0", steps=(
                StepDefinition(
                    id="a1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("ping",),
                    inputs={{"task": "ping"}},
                ),
            ))
            obs = RuntimeObservability(
                TelemetryConfig(
                    enabled=True,
                    trace_exporter=TraceExporterKind.LOCAL_JSON,
                    export_path={str(t1)!r},
                )
            )
            async with SQLiteDatabase(Path({str(db_b)!r})) as db:
                engine = ExecutionEngine(
                    tool_registry=tools,
                    provider_registry=providers,
                    persistence=SQLitePersistence(db),
                    security_policy=policy,
                    agent_fault_hook=hook,
                    observability=obs,
                )
                await engine.run(wf)

        asyncio.run(main())
        """
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, env=dict(os.environ))
    assert proc.returncode == 42

    tools = ToolRegistry()
    local_calls = 0

    def _ping_tripwire(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal local_calls
        local_calls += 1
        return {"pong": True}

    tools.register("ping", _ping_tripwire)
    providers = ProviderRegistry()
    providers.register(
        "mock",
        MockModelProvider(
            [
                mock_tool_calls_response([("c1", "ping", {})]),
                mock_final_response(content="recovered-demo-b"),
            ]
        ),
        default_model="mock-v1",
    )
    obs2 = RuntimeObservability(
        TelemetryConfig(
            enabled=True, trace_exporter=TraceExporterKind.LOCAL_JSON, export_path=str(t2)
        )
    )
    async with SQLiteDatabase(db_b) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            tool_registry=tools,
            provider_registry=providers,
            persistence=persistence,
            security_policy=_allow_all(),
            observability=obs2,
        )
        run_id = (await engine.list_interrupted_runs())[0]
        resumed = await engine.resume(run_id)
        segs = await persistence.list_trace_segments(run_id)
        metrics = await compute_persisted_metrics(persistence)
    obs2.shutdown()
    print(
        f"Resumed run_id={run_id} status={resumed.status.value} segments={len(segs)} "
        f"local_tool_reinvocations={local_calls} persisted_runs={metrics.runs_created}"
    )

    print("\n=== Demo C: Historical Replay (Zero Side Effects) ===")
    report = await ReplayEngine(db_path=db_b).replay(run_id, mode=ReplayMode.FULL_RECORDED)
    print(
        f"Replay status={report.verification_status.value} events={report.events_processed} "
        f"live_model_calls={report.live_model_calls} live_tool_calls={report.live_tool_calls} "
        f"state_matches={report.state_matches}"
    )

    print("\n=== Demo D: Incomplete Recording Detection ===")
    db_d = tmp / "demo_d_incomplete.db"
    db_d.write_bytes(db_b.read_bytes())
    async with SQLiteDatabase(db_d) as db, db.transaction() as conn:
        await conn.execute("UPDATE step_runs SET output_json = NULL WHERE run_id = ?", (run_id,))
    inc_report = await ReplayEngine(db_path=db_d).replay(run_id, mode=ReplayMode.FULL_RECORDED)
    print(
        f"Incomplete replay status={inc_report.verification_status.value} "
        f"missing={inc_report.missing_records}"
    )

    print("\n=== Demo E: Telemetry Failure Isolation ===")
    broken = _BrokenExporter()
    obs_e = RuntimeObservability(
        TelemetryConfig(enabled=True, trace_exporter=TraceExporterKind.NONE),
        span_exporter=broken,
    )
    funcs = FunctionRegistry()
    e_calls = 0

    def _f(a: dict[str, Any]) -> dict[str, Any]:
        nonlocal e_calls
        e_calls += 1
        return {"ok": True}

    funcs.register("f", _f, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    wf_e = WorkflowDefinition(
        name="demo-e-wf",
        version="1.0.0",
        steps=(StepDefinition(id="s1", type=StepType.FUNCTION, function="f", inputs={}),),
    )
    async with SQLiteDatabase(tmp / "demo_e.db") as db:
        eng_e = ExecutionEngine(
            function_registry=funcs,
            persistence=SQLitePersistence(db),
            security_policy=_allow_all(),
            observability=obs_e,
        )
        res_e = await eng_e.run(wf_e)
    print(
        f"Broken exporter run status={res_e.status.value} handler_calls={e_calls} "
        f"exporter_failures={broken.failures}"
    )


async def run_benchmarks(tmp: Path) -> None:
    print("\n=== Stage 9 Benchmarks (n=10 warm repetitions) ===")
    funcs = FunctionRegistry()
    funcs.register("f1", lambda a: {"v": 1}, side_effect=SideEffectCategory.PURE)
    funcs.register("f2", lambda a: {"v": 2}, side_effect=SideEffectCategory.PURE)
    wf = WorkflowDefinition(
        name="bench-wf",
        version="1.0.0",
        steps=(
            StepDefinition(id="s1", type=StepType.FUNCTION, function="f1", inputs={}),
            StepDefinition(id="s2", type=StepType.FUNCTION, function="f2", inputs={}),
        ),
    )

    async def _bench_mode(label: str, obs: RuntimeObservability | None, db_name: str) -> list[str]:
        db_p = tmp / db_name
        times_ms: list[float] = []
        run_ids: list[str] = []
        async with SQLiteDatabase(db_p) as db:
            eng = ExecutionEngine(
                function_registry=funcs,
                persistence=SQLitePersistence(db),
                security_policy=_allow_all(),
                observability=obs,
            )
            # Warmup
            r0 = await eng.run(wf)
            run_ids.append(r0.run_id)
            for _ in range(10):
                t0 = time.perf_counter()
                r = await eng.run(wf)
                times_ms.append((time.perf_counter() - t0) * 1000.0)
                run_ids.append(r.run_id)
        if obs is not None:
            obs.force_flush()
        sorted_t = sorted(times_ms)
        median = sorted_t[len(sorted_t) // 2]
        print(
            f"{label}: median={median:.2f}ms min={sorted_t[0]:.2f}ms "
            f"max={sorted_t[-1]:.2f}ms db_kb={db_p.stat().st_size / 1024:.1f}"
        )
        return run_ids

    run_ids_off = await _bench_mode("telemetry_disabled", None, "bench_off.db")
    trace_bench = tmp / "bench_traces.jsonl"
    obs_on = RuntimeObservability(
        TelemetryConfig(
            enabled=True,
            trace_exporter=TraceExporterKind.LOCAL_JSON,
            export_path=str(trace_bench),
        )
    )
    await _bench_mode("telemetry_local_json", obs_on, "bench_on.db")
    obs_on.shutdown()
    print(f"trace_export_kb={trace_bench.stat().st_size / 1024:.1f}")

    # Replay latency
    replay_times: list[float] = []
    total_events = 0
    replayer = ReplayEngine(db_path=tmp / "bench_off.db")
    for rid in run_ids_off[1:]:
        t0 = time.perf_counter()
        rep = await replayer.replay(rid, mode=ReplayMode.FULL_RECORDED)
        replay_times.append((time.perf_counter() - t0) * 1000.0)
        total_events += rep.events_processed
    sorted_r = sorted(replay_times)
    total_s = sum(replay_times) / 1000.0
    proc = psutil.Process(os.getpid())
    rss_mb = proc.memory_info().rss / (1024 * 1024)
    print(
        f"replay_full_recorded: median={sorted_r[len(sorted_r) // 2]:.2f}ms "
        f"events_per_sec={total_events / total_s:.0f} process_rss_mb={rss_mb:.2f}"
    )


async def main() -> None:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        await demo_a_observable_agent_and_mcp(tmp)
        await demo_b_and_c_and_d_and_e(tmp)
        await run_benchmarks(tmp)


if __name__ == "__main__":
    asyncio.run(main())
