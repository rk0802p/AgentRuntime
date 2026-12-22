"""Offline deterministic reference workflow (Stage 2).

DAG shape:
    load_input -> validate_records (parallel) -> merge_results
               -> compute_stats    (parallel) ->

Includes an intentionally failing variant to demonstrate failure propagation.
Run with:
    uv run python examples/deterministic_data_pipeline.py
"""

from __future__ import annotations

import asyncio
import statistics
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
from agentruntime.tools import FunctionRegistry


def build_registry() -> FunctionRegistry:
    registry = FunctionRegistry()

    def load_input(inp: dict[str, Any]) -> dict[str, Any]:
        rows = list(inp["rows"])
        return {"rows": rows, "count": len(rows)}

    def validate_records(inp: dict[str, Any]) -> dict[str, Any]:
        rows: list[dict[str, Any]] = inp["rows"]
        if inp.get("force_failure"):
            raise ValueError("Forced validation failure for demonstration.")
        invalid_ids = [r["id"] for r in rows if r.get("score") is None or r["score"] < 0]
        return {"valid": len(invalid_ids) == 0, "invalid_ids": invalid_ids}

    def compute_stats(inp: dict[str, Any]) -> dict[str, Any]:
        scores = [float(r["score"]) for r in inp["rows"] if r.get("score") is not None]
        return {
            "count": len(scores),
            "mean": round(statistics.fmean(scores), 2) if scores else 0.0,
            "median": round(statistics.median(scores), 2) if scores else 0.0,
        }

    def merge_results(inp: dict[str, Any]) -> dict[str, Any]:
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


async def main() -> None:
    sample_rows = [
        {"id": "r1", "score": 82.0},
        {"id": "r2", "score": 91.5},
        {"id": "r3", "score": 76.0},
        {"id": "r4", "score": 88.0},
    ]

    engine = ExecutionEngine(function_registry=build_registry(), max_concurrency=4)
    wf = build_workflow(max_concurrency=4)

    ok_result = await engine.run(wf, inputs={"rows": sample_rows, "force_failure": False})
    print("HAPPY PATH:", ok_result.status.value)
    print("  max_observed_concurrency:", ok_result.max_observed_concurrency)
    print("  stats:", dict(ok_result.outputs["stats"]))
    print("  events:", len(ok_result.events))

    fail_result = await engine.run(wf, inputs={"rows": sample_rows, "force_failure": True})
    print("FAILURE PATH:", fail_result.status.value)
    print("  step_statuses:", {k: v.value for k, v in fail_result.step_statuses.items()})
    print("  skipped_reasons:", dict(fail_result.skipped_reasons))
    print("  independent stats retained:", dict(fail_result.outputs["stats"]))


if __name__ == "__main__":
    asyncio.run(main())
