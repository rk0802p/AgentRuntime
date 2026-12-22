"""Offline deterministic reference workflow (Stages 2-3).

DAG shape:
    load_input -> validate_records (parallel) -> merge_results
               -> compute_stats    (parallel) ->

Includes an intentionally failing variant to demonstrate failure propagation.

Examples:
    # In-memory execution:
    uv run python examples/deterministic_data_pipeline.py

    # Durable SQLite execution (prints run IDs for fresh-process inspection):
    uv run python examples/deterministic_data_pipeline.py --db ./demo.db

    # Fresh-process read-only inspection (executes zero handlers):
    uv run python examples/deterministic_data_pipeline.py --db ./demo.db --inspect <run_id>

    # Resume an interrupted run after crash recovery validation:
    uv run python examples/deterministic_data_pipeline.py --db ./demo.db --resume <run_id>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from agentruntime.core import ExecutionEngine
from agentruntime.models import (
    OutputRef,
    RuntimeConfig,
    StepDefinition,
    StepDependency,
    StepType,
    WorkflowDefinition,
)
from agentruntime.models.common import deep_thaw
from agentruntime.persistence import SQLiteDatabase, SQLitePersistence
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools import FunctionRegistry

_TEST_ALLOW_ALL = SecurityPolicy(
    policy_id="test-allow-all",
    version="1.0.0",
    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
)


def build_registry(
    *,
    stall_step: str | None = None,
    signal_file: Path | None = None,
    call_log: Path | None = None,
) -> FunctionRegistry:
    registry = FunctionRegistry()

    def _record(step_name: str) -> None:
        if call_log is not None:
            with call_log.open("a", encoding="utf-8") as fh:
                fh.write(f"{step_name}\n")

    def _maybe_stall(step_name: str) -> None:
        if stall_step == step_name and signal_file is not None:
            signal_file.write_text(f"STALLED:{step_name}", encoding="utf-8")
            time.sleep(30.0)

    def load_input(inp: dict[str, Any]) -> dict[str, Any]:
        _record("load")
        _maybe_stall("load")
        rows = list(inp["rows"])
        return {"rows": rows, "count": len(rows)}

    def validate_records(inp: dict[str, Any]) -> dict[str, Any]:
        _record("validate")
        _maybe_stall("validate")
        rows: list[dict[str, Any]] = inp["rows"]
        if inp.get("force_failure"):
            raise ValueError("Forced validation failure for demonstration.")
        invalid_ids = [r["id"] for r in rows if r.get("score") is None or r["score"] < 0]
        return {"valid": len(invalid_ids) == 0, "invalid_ids": invalid_ids}

    def compute_stats(inp: dict[str, Any]) -> dict[str, Any]:
        _record("stats")
        _maybe_stall("stats")
        scores = [float(r["score"]) for r in inp["rows"] if r.get("score") is not None]
        return {
            "count": len(scores),
            "mean": round(statistics.fmean(scores), 2) if scores else 0.0,
            "median": round(statistics.median(scores), 2) if scores else 0.0,
        }

    def merge_results(inp: dict[str, Any]) -> dict[str, Any]:
        _record("merge")
        _maybe_stall("merge")
        return {
            "valid": inp["valid"],
            "mean": inp["mean"],
            "status": "accepted" if inp["valid"] else "review_required",
        }

    registry.register("pipeline.load", load_input)
    registry.register("pipeline.validate", validate_records)
    registry.register("pipeline.stats", compute_stats)
    registry.register("pipeline.merge", merge_results)
    return registry


def build_workflow(max_concurrency: int = 4) -> WorkflowDefinition:
    return WorkflowDefinition(
        name="deterministic_data_pipeline",
        version="1.0.0",
        description="Load -> (Validate || Stats) -> Merge",
        runtime=RuntimeConfig(max_concurrency=max_concurrency),
        steps=(
            StepDefinition(
                id="load",
                type=StepType.FUNCTION,
                function="pipeline.load",
                outputs=("rows", "count"),
            ),
            StepDefinition(
                id="validate",
                type=StepType.FUNCTION,
                function="pipeline.validate",
                depends_on=(StepDependency(step_id="load", required_output="rows"),),
                input_refs={"rows": OutputRef(step_id="load", output_key="rows")},
                outputs=("valid", "invalid_ids"),
            ),
            StepDefinition(
                id="stats",
                type=StepType.FUNCTION,
                function="pipeline.stats",
                depends_on=(StepDependency(step_id="load", required_output="rows"),),
                input_refs={"rows": OutputRef(step_id="load", output_key="rows")},
                outputs=("count", "mean", "median"),
            ),
            StepDefinition(
                id="merge",
                type=StepType.FUNCTION,
                function="pipeline.merge",
                depends_on=(
                    StepDependency(step_id="validate"),
                    StepDependency(step_id="stats"),
                ),
                input_refs={
                    "valid": OutputRef(step_id="validate", output_key="valid"),
                    "mean": OutputRef(step_id="stats", output_key="mean"),
                },
                outputs=("valid", "mean", "status"),
            ),
        ),
    )


async def _run_and_report(engine: ExecutionEngine, wf: WorkflowDefinition) -> tuple[str, str]:
    sample_rows = [
        {"id": "r1", "score": 82.0},
        {"id": "r2", "score": 91.5},
        {"id": "r3", "score": 76.0},
        {"id": "r4", "score": 88.0},
    ]

    ok_result = await engine.run(wf, inputs={"rows": sample_rows, "force_failure": False})
    print(f"HAPPY PATH ({ok_result.run_id}): {ok_result.status.value}")
    print("  max_observed_concurrency:", ok_result.max_observed_concurrency)
    print("  stats:", dict(ok_result.outputs["stats"]))
    print("  events:", len(ok_result.events))

    fail_result = await engine.run(wf, inputs={"rows": sample_rows, "force_failure": True})
    print(f"FAILURE PATH ({fail_result.run_id}): {fail_result.status.value}")
    print("  step_statuses:", {k: v.value for k, v in fail_result.step_statuses.items()})
    print("  skipped_reasons:", dict(fail_result.skipped_reasons))
    print("  independent stats retained:", dict(fail_result.outputs["stats"]))
    return ok_result.run_id, fail_result.run_id


async def _inspect_run(db_path: Path, run_id: str) -> None:
    """Inspect a persisted run read-only without constructing any handler registry."""
    async with SQLiteDatabase(db_path, read_only=True) as db:
        persistence = SQLitePersistence(db)
        info = await persistence.inspect_run(run_id)
        report = await db.verify_integrity()
        summary = {
            "workflow": f"{info.workflow_version.name}@{info.workflow_version.version}",
            "definition_hash": info.workflow_version.definition_hash,
            "run_id": info.run.context.run_id,
            "status": info.run.context.status.value,
            "error_code": info.run.error_code,
            "steps": {
                rec.execution.step_id: {
                    "status": rec.execution.status.value,
                    "output": rec.output,
                    "error_code": rec.execution.error_code,
                    "skipped_reason": rec.skipped_reason,
                }
                for rec in info.steps
            },
            "event_count": len(info.events),
            "checkpoint_sequence": (
                info.latest_checkpoint.sequence if info.latest_checkpoint else None
            ),
            "checkpoint_checksum": (
                info.latest_checkpoint.checksum if info.latest_checkpoint else None
            ),
            "integrity_ok": report.ok,
        }
        print(json.dumps(summary, indent=2, sort_keys=True))


async def main() -> None:
    parser = argparse.ArgumentParser(description="AgentRuntime deterministic data pipeline demo.")
    parser.add_argument("--db", type=Path, default=None, help="Path to local SQLite database.")
    parser.add_argument(
        "--inspect",
        type=str,
        default=None,
        help="Read-only inspect the specified run ID (no handlers executed).",
    )
    parser.add_argument(
        "--resume",
        type=str,
        default=None,
        help="Recover and resume the specified interrupted run ID.",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Optional explicit run ID for single-run execution.",
    )
    parser.add_argument(
        "--crash-in-step",
        type=str,
        default=None,
        help="Test-only: stall inside the specified step after writing --signal-file.",
    )
    parser.add_argument(
        "--signal-file",
        type=Path,
        default=None,
        help="Test-only: signal file path written before stalling.",
    )
    parser.add_argument(
        "--call-log",
        type=Path,
        default=None,
        help="Optional file recording invoked step names (one per line).",
    )
    args = parser.parse_args()

    if args.inspect is not None:
        if args.db is None:
            raise SystemExit("--inspect requires --db <path>.")
        await _inspect_run(args.db, args.inspect)
        return

    if args.resume is not None:
        if args.db is None:
            raise SystemExit("--resume requires --db <path>.")
        async with SQLiteDatabase(args.db) as db:
            persistence = SQLitePersistence(db)
            engine = ExecutionEngine(
                function_registry=build_registry(call_log=args.call_log),
                max_concurrency=4,
                persistence=persistence,
                security_policy=_TEST_ALLOW_ALL,
            )
            res = await engine.resume(args.resume)
            report = await db.verify_integrity()
            recovery_events = [
                e.event_type.value for e in res.events if e.event_type.value.startswith("recovery.")
            ]
            print(
                json.dumps(
                    {
                        "run_id": res.run_id,
                        "status": res.status.value,
                        "outputs": deep_thaw(res.outputs),
                        "recovery_events": recovery_events,
                        "integrity_ok": report.ok,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        return

    wf = build_workflow(max_concurrency=4)
    if args.db is None:
        engine = ExecutionEngine(
            function_registry=build_registry(call_log=args.call_log),
            max_concurrency=4,
            security_policy=_TEST_ALLOW_ALL,
        )
        await _run_and_report(engine, wf)
        return

    async with SQLiteDatabase(args.db) as db:
        persistence = SQLitePersistence(db)
        engine = ExecutionEngine(
            function_registry=build_registry(
                stall_step=args.crash_in_step,
                signal_file=args.signal_file,
                call_log=args.call_log,
            ),
            max_concurrency=4,
            persistence=persistence,
            security_policy=_TEST_ALLOW_ALL,
        )
        if args.crash_in_step is not None:
            sample_rows = [
                {"id": "r1", "score": 82.0},
                {"id": "r2", "score": 91.5},
                {"id": "r3", "score": 76.0},
                {"id": "r4", "score": 88.0},
            ]
            await engine.run(
                wf,
                inputs={"rows": sample_rows, "force_failure": False},
                run_id=args.run_id,
            )
            return
        ok_id, fail_id = await _run_and_report(engine, wf)
        report = await db.verify_integrity()
        print("INTEGRITY CHECK:", "ok" if report.ok else report.integrity_messages)
        cmd = "uv run python examples/deterministic_data_pipeline.py"
        print(f"INSPECT HAPPY: {cmd} --db {args.db} --inspect {ok_id}")
        print(f"INSPECT FAIL : {cmd} --db {args.db} --inspect {fail_id}")


if __name__ == "__main__":
    asyncio.run(main())
