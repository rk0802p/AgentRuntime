"""Reproducible local benchmark suite for AgentRuntime (Stage 12).

Records environment metadata, raw sample arrays, summary statistics, and
process-tree memory using ``psutil`` and ``tracemalloc``. Keeps SQLite
durability-first settings (WAL + synchronous=FULL) unchanged.
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

import psutil

from agentruntime import Runtime
from agentruntime.core.engine import ExecutionEngine
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.observability.config import TelemetryConfig, TraceExporterKind
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_ALLOW_ALL = SecurityPolicy(
    policy_id="bench-allow",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


def _summarize(samples: list[float]) -> dict[str, Any]:
    ordered = sorted(samples)
    n = len(ordered)
    p95 = ordered[min(n - 1, int(0.95 * n))] if n >= 20 else None
    return {
        "n": n,
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
        "median_ms": round(statistics.median(ordered), 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
        "stdev_ms": round(statistics.stdev(ordered), 3) if n >= 2 else 0.0,
        "p95_ms": round(p95, 3) if p95 is not None else None,
        "raw_ms": [round(s, 3) for s in samples],
    }


def _git_info() -> dict[str, Any]:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=_REPO_ROOT, text=True).strip()
    dirty = bool(
        subprocess.check_output(["git", "status", "--short"], cwd=_REPO_ROOT, text=True).strip()
    )
    return {"commit": sha, "dirty": dirty}


def _make_linear_wf(steps: int, name: str = "lin") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        steps=tuple(
            StepDefinition(
                id=f"s{i}",
                type=StepType.FUNCTION,
                function="bench.inc",
                depends_on=(StepDependency(step_id=f"s{i - 1}"),) if i > 0 else (),
                inputs={"v": i},
            )
            for i in range(steps)
        ),
    )


def _make_parallel_wf(width: int, name: str = "par") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        steps=tuple(
            StepDefinition(
                id=f"p{i}", type=StepType.FUNCTION, function="bench.inc", inputs={"v": i}
            )
            for i in range(width)
        ),
    )


async def run_benchmarks() -> dict[str, Any]:
    proc = psutil.Process(os.getpid())
    vm = psutil.virtual_memory()
    initial_rss_mb = proc.memory_info().rss / (1024 * 1024)
    git_meta = _git_info()

    env_meta: dict[str, Any] = {
        "benchmark_version": "1.0.0",
        "git_commit": git_meta["commit"],
        "git_dirty": git_meta["dirty"],
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpu_count_logical": os.cpu_count(),
        "ram_total_mb": round(vm.total / (1024 * 1024), 1),
        "ram_available_mb": round(vm.available / (1024 * 1024), 1),
        "sqlite_mode": "WAL + synchronous=FULL + foreign_keys=ON",
        "initial_rss_mb": round(initial_rss_mb, 2),
        "note": (
            "Local CPU-only benchmark. Warm lightweight scenarios run n=30 (p95 reported). "
            "Expensive scenarios run smaller explicitly labeled samples (p95 omitted)."
        ),
    }

    fns = FunctionRegistry()
    fns.register(
        "bench.inc", lambda inp: {"v": int(inp["v"]) + 1}, side_effect=SideEffectCategory.PURE
    )

    results: dict[str, dict[str, Any]] = {}

    # 1. In-memory deterministic DAGs (warm, n=30)
    mem_engine = ExecutionEngine(
        function_registry=fns, max_concurrency=4, security_policy=_ALLOW_ALL
    )
    for label, wf in (
        ("inmemory_1_step", _make_linear_wf(1, "im1")),
        ("inmemory_5_step_linear", _make_linear_wf(5, "im5")),
        ("inmemory_20_step_linear", _make_linear_wf(20, "im20")),
        ("inmemory_100_step_linear", _make_linear_wf(100, "im100")),
        ("inmemory_20_step_parallel_c4", _make_parallel_wf(20, "imp20")),
    ):
        await mem_engine.run(wf)  # warmup
        samples: list[float] = []
        for _ in range(30):
            t0 = time.perf_counter()
            r = await mem_engine.run(wf)
            samples.append((time.perf_counter() - t0) * 1000.0)
            assert r.status is RunStatus.SUCCEEDED
        results[label] = _summarize(samples)

    # 2. Durable SQLite execution (warm, n=10) + telemetry comparison + replay
    tracemalloc.start()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        db_dur = tmp_dir / "durable.db"
        wf5 = _make_linear_wf(5, "dur5")
        async with Runtime(
            database=db_dur, max_concurrency=4, security_policy=_ALLOW_ALL, function_registry=fns
        ) as rt:
            await rt.run(wf5)  # warmup
            samples_dur: list[float] = []
            last_run_id = ""
            for _ in range(10):
                t0 = time.perf_counter()
                r = await rt.run(wf5)
                samples_dur.append((time.perf_counter() - t0) * 1000.0)
                last_run_id = r.id
            results["sqlite_5_step_telemetry_disabled"] = _summarize(samples_dur)

            # Replay (warm, n=20)
            await rt.replay(last_run_id)  # warmup
            samples_rep: list[float] = []
            for _ in range(20):
                t0 = time.perf_counter()
                rep = await rt.replay(last_run_id)
                samples_rep.append((time.perf_counter() - t0) * 1000.0)
                assert rep.live_model_calls == 0
            results["replay_5_step_full"] = _summarize(samples_rep)

        # Telemetry enabled (local JSONL export, warm, n=10)
        db_otel = tmp_dir / "otel.db"
        export_path = tmp_dir / "traces.jsonl"
        tel_cfg = TelemetryConfig(
            enabled=True,
            trace_exporter=TraceExporterKind.LOCAL_JSON,
            export_path=str(export_path),
        )
        async with Runtime(
            database=db_otel,
            max_concurrency=4,
            security_policy=_ALLOW_ALL,
            function_registry=fns,
            telemetry=tel_cfg,
        ) as rt_tel:
            await rt_tel.run(wf5)  # warmup
            samples_otel: list[float] = []
            for _ in range(10):
                t0 = time.perf_counter()
                r = await rt_tel.run(wf5)
                samples_otel.append((time.perf_counter() - t0) * 1000.0)
                assert r.status is RunStatus.SUCCEEDED
            results["sqlite_5_step_telemetry_local_json"] = _summarize(samples_otel)

        # CLI cold inspect latency (n=3)
        samples_cli: list[float] = []
        for _ in range(3):
            t0 = time.perf_counter()
            p = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agentruntime.cli.main",
                    "run",
                    "inspect",
                    last_run_id,
                    "--db",
                    str(db_dur),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            samples_cli.append((time.perf_counter() - t0) * 1000.0)
            assert json.loads(p.stdout)["status"] == "succeeded"
        results["cli_cold_inspect_subprocess"] = _summarize(samples_cli)

    _, peak_traced_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    peak_rss_mb = proc.memory_info().rss / (1024 * 1024)
    env_meta["peak_main_rss_mb"] = round(peak_rss_mb, 2)
    env_meta["peak_traced_python_kb"] = round(peak_traced_bytes / 1024.0, 1)

    return {"environment": env_meta, "results": results}


def write_artifacts(data: dict[str, Any], out_dir: Path) -> None:
    raw_dir = out_dir / "raw"
    sum_dir = out_dir / "summaries"
    raw_dir.mkdir(parents=True, exist_ok=True)
    sum_dir.mkdir(parents=True, exist_ok=True)

    (raw_dir / "benchmark_environment.json").write_text(
        json.dumps(data["environment"], indent=2), encoding="utf-8"
    )
    (raw_dir / "benchmark_results.json").write_text(
        json.dumps(data["results"], indent=2), encoding="utf-8"
    )

    csv_path = raw_dir / "benchmark_results.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["scenario", "n", "min_ms", "median_ms", "mean_ms", "p95_ms", "max_ms", "stdev_ms"]
        )
        for name, stats in data["results"].items():
            writer.writerow(
                [
                    name,
                    stats["n"],
                    stats["min_ms"],
                    stats["median_ms"],
                    stats["mean_ms"],
                    "" if stats["p95_ms"] is None else stats["p95_ms"],
                    stats["max_ms"],
                    stats["stdev_ms"],
                ]
            )

    env = data["environment"]
    lines = [
        "# Benchmark Summary (Stage 12)",
        "",
        f"- Commit: `{env['git_commit']}` (dirty: `{env['git_dirty']}`)",
        f"- OS: `{env['os']}` | Python: `{env['python']}`",
        f"- RAM: `{env['ram_total_mb']} MB` total / `{env['ram_available_mb']} MB` available",
        f"- SQLite: `{env['sqlite_mode']}`",
        f"- RSS: `{env['initial_rss_mb']} MB` initial -> "
        f"`{env['peak_main_rss_mb']} MB` peak main process",
        f"- Peak traced Python allocations (durable/OTel/CLI section): "
        f"`{env['peak_traced_python_kb']} KB`",
        "",
        "| Scenario | n | Min (ms) | Median (ms) | Mean (ms) | p95 (ms) | Max (ms) | Stdev (ms) |",
        "|----------|---|----------|-------------|-----------|----------|----------|------------|",
    ]
    for name, stats in data["results"].items():
        p95 = "n/a" if stats["p95_ms"] is None else f"{stats['p95_ms']:.3f}"
        lines.append(
            f"| `{name}` | {stats['n']} | {stats['min_ms']:.3f} | {stats['median_ms']:.3f} | "
            f"{stats['mean_ms']:.3f} | {p95} | {stats['max_ms']:.3f} | {stats['stdev_ms']:.3f} |"
        )
    lines.append("")
    (sum_dir / "benchmark_summary.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    output = asyncio.run(run_benchmarks())
    write_artifacts(output, Path(__file__).parent / "results")
    print(
        json.dumps(
            {"scenarios": len(output["results"]), "commit": output["environment"]["git_commit"]}
        )
    )
