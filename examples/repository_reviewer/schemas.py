"""Structured schemas for the Repository Review Agent reference workflow."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ReviewFinding(BaseModel):
    """Single code review finding grounded in the inspected fixture repository."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    finding_id: str = Field(min_length=1)
    severity: Literal["low", "medium", "high", "critical"]
    file: str = Field(min_length=1)
    line: int | None = Field(default=None, ge=1)
    description: str = Field(min_length=1)
    evidence: str = Field(min_length=1)
    remediation: str = Field(min_length=1)


class ReviewReport(BaseModel):
    """Validated final structured review report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    repository: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    source: Literal["scripted_fixture_review", "live_model_review"]
    findings: tuple[ReviewFinding, ...]


REVIEW_REPORT_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["repository", "summary", "source", "findings"],
    "additionalProperties": False,
    "properties": {
        "repository": {"type": "string"},
        "summary": {"type": "string"},
        "source": {"type": "string", "enum": ["scripted_fixture_review", "live_model_review"]},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "finding_id",
                    "severity",
                    "file",
                    "description",
                    "evidence",
                    "remediation",
                ],
                "additionalProperties": False,
                "properties": {
                    "finding_id": {"type": "string"},
                    "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "description": {"type": "string"},
                    "evidence": {"type": "string"},
                    "remediation": {"type": "string"},
                },
            },
        },
    },
}
