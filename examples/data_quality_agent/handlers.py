"""Deterministic data-quality handlers and least-privilege policy."""

from __future__ import annotations

import csv
import statistics
from pathlib import Path
from typing import Any

from examples.data_quality_agent.schemas import (
    DataQualityExplanation,
    ValidatedDataQualityReport,
)
from pydantic import ValidationError

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.tool import SideEffectCategory
from agentruntime.providers.mock import MockModelProvider, mock_final_response
from agentruntime.security.filesystem import FilesystemGuard
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry

DEFAULT_FIXTURES_DIR = Path(__file__).parent / "fixtures"
REQUIRED_COLUMNS = ("id", "score", "category")
SCORE_MIN = 0.0
SCORE_MAX = 100.0


def build_security_policy() -> SecurityPolicy:
    """Allow only deterministic data-quality handlers; deny everything else."""
    return SecurityPolicy(
        policy_id="data-quality-least-privilege",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-dq-handlers",
                handler_names=(
                    "dq.load_csv",
                    "dq.validate_schema",
                    "dq.detect_missing",
                    "dq.detect_duplicates",
                    "dq.compute_stats",
                    "dq.merge_findings",
                    "dq.validate_report",
                ),
                effect=PolicyDecision.ALLOW,
            ),
        ),
    )


def build_registries(
    *,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    fail_step: str | None = None,
    invocation_counter: dict[str, int] | None = None,
) -> FunctionRegistry:
    """Register pure/read-only deterministic data-quality handlers."""
    guard = FilesystemGuard([fixtures_dir], allow_write=False, max_file_bytes=262_144)
    counts = invocation_counter if invocation_counter is not None else {}

    def _bump(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1
        if fail_step == name:
            raise RuntimeError(f"Injected failure in {name}")

    def load_csv(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.load_csv")
        dataset_name = str(inp.get("dataset", "clean.csv"))
        path = guard.validate_read_path(dataset_name)
        if not path.exists():
            raise FileNotFoundError(f"Dataset not found: {dataset_name}")
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            columns = list(reader.fieldnames or [])
            rows = [dict(row) for row in reader]
        return {
            "dataset": dataset_name,
            "columns": columns,
            "rows": rows,
            "record_count": len(rows),
            "column_count": len(columns),
        }

    def validate_schema(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.validate_schema")
        columns = list(inp["columns"])
        rows = list(inp["rows"])
        missing_columns = [c for c in REQUIRED_COLUMNS if c not in columns]
        invalid_type_count = 0
        out_of_range_count = 0
        errors: list[str] = []
        if missing_columns:
            errors.append(f"Missing required columns: {', '.join(missing_columns)}")
        else:
            for idx, row in enumerate(rows, start=1):
                raw = str(row.get("score", "")).strip()
                if raw == "":
                    continue
                try:
                    val = float(raw)
                except ValueError:
                    invalid_type_count += 1
                    errors.append(f"Row {idx}: invalid numeric score '{raw}'")
                    continue
                if val < SCORE_MIN or val > SCORE_MAX:
                    out_of_range_count += 1
                    errors.append(f"Row {idx}: score {val} outside [{SCORE_MIN}, {SCORE_MAX}]")
        return {
            "schema_valid": not missing_columns,
            "missing_columns": missing_columns,
            "invalid_type_count": invalid_type_count,
            "out_of_range_count": out_of_range_count,
            "validation_errors": errors,
        }

    def detect_missing(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.detect_missing")
        columns = list(inp["columns"])
        rows = list(inp["rows"])
        missing_by_column: dict[str, int] = {col: 0 for col in columns}
        for row in rows:
            for col in columns:
                if str(row.get(col, "")).strip() == "":
                    missing_by_column[col] += 1
        return {
            "missing_by_column": missing_by_column,
            "total_missing": sum(missing_by_column.values()),
        }

    def detect_duplicates(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.detect_duplicates")
        columns = list(inp["columns"])
        rows = list(inp["rows"])
        seen: set[tuple[str, ...]] = set()
        duplicate_count = 0
        for row in rows:
            key = tuple(str(row.get(col, "")) for col in columns)
            if key in seen:
                duplicate_count += 1
            else:
                seen.add(key)
        return {"duplicate_count": duplicate_count}

    def compute_stats(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.compute_stats")
        rows = list(inp["rows"])
        values: list[float] = []
        for row in rows:
            raw = str(row.get("score", "")).strip()
            if raw == "":
                continue
            try:
                values.append(float(raw))
            except ValueError:
                continue
        if not values:
            return {"score_stats": {"count": 0, "min": None, "max": None, "mean": None}}
        return {
            "score_stats": {
                "count": len(values),
                "min": min(values),
                "max": max(values),
                "mean": statistics.fmean(values),
            }
        }

    def merge_findings(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.merge_findings")
        merged = {
            "dataset": inp["dataset"],
            "record_count": inp["record_count"],
            "column_count": inp["column_count"],
            "schema_valid": inp["schema_valid"],
            "missing_columns": inp["missing_columns"],
            "invalid_type_count": inp["invalid_type_count"],
            "out_of_range_count": inp["out_of_range_count"],
            "validation_errors": inp["validation_errors"],
            "missing_by_column": inp["missing_by_column"],
            "duplicate_count": inp["duplicate_count"],
            "score_stats": inp["score_stats"],
        }
        return {"metrics": merged}

    def validate_report(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("dq.validate_report")
        metrics = dict(inp["metrics"])
        raw_expl = (
            dict(inp["explanation"])
            if "explanation" in inp
            else {
                "summary": inp.get("summary"),
                "source": inp.get("source"),
                "claimed_record_count": inp.get("claimed_record_count"),
                "claimed_duplicate_count": inp.get("claimed_duplicate_count"),
                "prioritized_actions": inp.get("prioritized_actions", ()),
            }
        )
        try:
            explanation = DataQualityExplanation.model_validate(raw_expl)
        except ValidationError as exc:
            raise WorkflowValidationError(
                f"Invalid explanation schema: {exc}",
                code="INVALID_EXPLANATION_SCHEMA",
            ) from exc
        # Grounding check: model explanation MUST NOT contradict computed metrics.
        if explanation.claimed_record_count != int(metrics["record_count"]):
            raise WorkflowValidationError(
                "Model explanation contradicted deterministic record_count.",
                code="UNGROUNDED_METRIC_CLAIM",
            )
        if explanation.claimed_duplicate_count != int(metrics["duplicate_count"]):
            raise WorkflowValidationError(
                "Model explanation contradicted deterministic duplicate_count.",
                code="UNGROUNDED_METRIC_CLAIM",
            )
        report = ValidatedDataQualityReport(
            dataset=str(metrics["dataset"]),
            metrics=metrics,
            explanation=explanation,
        )
        return {"report": report.model_dump(mode="json"), "grounded": True}

    reg = FunctionRegistry()
    reg.register("dq.load_csv", load_csv, side_effect=SideEffectCategory.READ_ONLY)
    reg.register("dq.validate_schema", validate_schema, side_effect=SideEffectCategory.PURE)
    reg.register("dq.detect_missing", detect_missing, side_effect=SideEffectCategory.PURE)
    reg.register("dq.detect_duplicates", detect_duplicates, side_effect=SideEffectCategory.PURE)
    reg.register("dq.compute_stats", compute_stats, side_effect=SideEffectCategory.PURE)
    reg.register("dq.merge_findings", merge_findings, side_effect=SideEffectCategory.PURE)
    reg.register("dq.validate_report", validate_report, side_effect=SideEffectCategory.PURE)
    return reg


def build_scripted_explainer_provider(
    *,
    record_count: int,
    duplicate_count: int,
    summary: str = "Scripted deterministic explanation grounded in computed CSV statistics.",
) -> MockModelProvider:
    """Offline mock explainer returning explicitly labeled structured explanation."""
    return MockModelProvider(
        [
            mock_final_response(
                structured_output={
                    "summary": summary,
                    "source": "scripted_fixture_explanation",
                    "claimed_record_count": record_count,
                    "claimed_duplicate_count": duplicate_count,
                    "prioritized_actions": [
                        "Quarantine rows with invalid numeric scores.",
                        "Deduplicate repeated record keys before downstream ingestion.",
                    ],
                }
            )
        ],
        name="mock-explainer",
    )
