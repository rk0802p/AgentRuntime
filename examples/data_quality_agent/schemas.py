"""Structured schemas for the Data Quality and Validation Agent workflow."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class DataQualityExplanation(BaseModel):
    """Model-generated narrative explanation referencing immutable computed metrics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: str = Field(min_length=1)
    source: Literal["scripted_fixture_explanation", "live_model_explanation"]
    claimed_record_count: int = Field(ge=0)
    claimed_duplicate_count: int = Field(ge=0)
    prioritized_actions: tuple[str, ...]


class ValidatedDataQualityReport(BaseModel):
    """Final hybrid report combining deterministic metrics with validated explanation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset: str = Field(min_length=1)
    metrics: dict[str, Any]
    explanation: DataQualityExplanation
