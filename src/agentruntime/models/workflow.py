"""Workflow definition, versioning, budget, and retry contracts."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_validator, model_validator

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    OutputKey,
    SemVer,
    Sha256Hex,
    StepId,
    UtcDatetime,
    canonical_json,
    reject_json_constant,
    sha256_hex,
)


class StepType(StrEnum):
    """Supported workflow step execution categories."""

    FUNCTION = "function"
    TOOL = "tool"
    AGENT = "agent"


class ApprovalRequirement(StrEnum):
    """Whether a step requires human approval before executing."""

    NONE = "none"
    REQUIRED = "required"


class RuntimeConfig(FrozenContract):
    """Execution parameters attached to a workflow definition."""

    max_concurrency: int = Field(default=4, ge=1, le=64)
    timeout_seconds: float = Field(default=300.0, gt=0.0, le=86400.0)


class RetryPolicy(FrozenContract):
    """Bounded retry configuration for a step."""

    max_attempts: int = Field(default=1, ge=1, le=20)
    initial_delay_seconds: float = Field(default=1.0, ge=0.0, le=3600.0)
    max_delay_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    backoff_multiplier: float = Field(default=2.0, ge=1.0, le=10.0)
    jitter_ratio: float = Field(default=0.1, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_delay_bounds(self) -> Self:
        if self.max_delay_seconds < self.initial_delay_seconds:
            raise ValueError("max_delay_seconds must be >= initial_delay_seconds.")
        return self


class ExecutionBudget(FrozenContract):
    """Bounded resource and call limits for a workflow run."""

    max_model_calls: int = Field(default=20, ge=0, le=10_000)
    max_tool_calls: int = Field(default=50, ge=0, le=10_000)
    max_agent_iterations: int = Field(default=10, ge=0, le=1_000)
    max_total_tokens: int | None = Field(default=None, ge=1, le=100_000_000)
    max_tool_output_bytes: int = Field(default=65_536, ge=1, le=10_485_760)


class StepDependency(FrozenContract):
    """Explicit dependency edge pointing to an upstream step."""

    step_id: StepId
    required_output: OutputKey | None = None


class OutputRef(FrozenContract):
    """Reference binding a step input key to an upstream step's declared output."""

    step_id: StepId
    output_key: OutputKey


def _validate_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    # Round-trip through canonical_json to reject non-JSON values and NaN/Inf.
    canonical_json(value)
    return value


class StepDefinition(FrozenContract):
    """Immutable declaration of a single workflow step."""

    id: StepId
    type: StepType
    description: str = Field(default="", max_length=1000)
    function: Identifier | None = None
    tool: Identifier | None = None
    provider: Identifier | None = None
    allowed_tools: tuple[Identifier, ...] = ()
    depends_on: tuple[StepDependency, ...] = ()
    inputs: dict[str, Any] = Field(default_factory=dict)
    input_refs: dict[str, OutputRef] = Field(default_factory=dict)
    outputs: tuple[OutputKey, ...] = ()
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=86400.0)
    approval: ApprovalRequirement = ApprovalRequirement.NONE

    @field_validator("inputs")
    @classmethod
    def _inputs_must_be_canonical_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_json_dict(value)

    @model_validator(mode="after")
    def _validate_step_type_fields(self) -> Self:
        if self.type is StepType.FUNCTION:
            if self.function is None:
                raise ValueError("Function steps must specify 'function'.")
            if self.tool is not None or self.provider is not None or self.allowed_tools:
                raise ValueError(
                    "Function steps cannot specify 'tool', 'provider', or 'allowed_tools'."
                )
        elif self.type is StepType.TOOL:
            if self.tool is None:
                raise ValueError("Tool steps must specify 'tool'.")
            if self.function is not None or self.provider is not None or self.allowed_tools:
                raise ValueError(
                    "Tool steps cannot specify 'function', 'provider', or 'allowed_tools'."
                )
        elif self.type is StepType.AGENT:
            if self.provider is None:
                raise ValueError("Agent steps must specify 'provider'.")
            if self.function is not None or self.tool is not None:
                raise ValueError("Agent steps cannot specify 'function' or 'tool'.")

        # Reject duplicate output keys within the same step declaration.
        if len(set(self.outputs)) != len(self.outputs):
            raise ValueError(f"Step '{self.id}' declares duplicate output keys.")

        # Reject overlapping static input keys and dynamic input_ref keys.
        overlap = set(self.inputs).intersection(self.input_refs)
        if overlap:
            raise ValueError(
                f"Step '{self.id}' defines keys in both 'inputs' and 'input_refs': "
                f"{sorted(overlap)}."
            )
        return self


class WorkflowDefinition(FrozenContract):
    """Immutable, versioned workflow definition contract (JSON + strict Pydantic).

    Note: ``definition_hash()`` hashes the workflow definition itself. It does NOT
    prove that externally registered handler implementations are unchanged.
    """

    name: Identifier
    version: SemVer
    description: str = Field(default="", max_length=2000)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    budget: ExecutionBudget = Field(default_factory=ExecutionBudget)
    steps: tuple[StepDefinition, ...] = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("metadata")
    @classmethod
    def _metadata_must_be_canonical_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_json_dict(value)

    @classmethod
    def from_json(cls, raw: str) -> WorkflowDefinition:
        """Parse and strictly validate a workflow definition from a JSON string."""
        try:
            data = json.loads(raw, parse_constant=reject_json_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            raise WorkflowValidationError(
                f"Invalid workflow JSON: {exc}",
                code="INVALID_JSON",
            ) from exc
        if not isinstance(data, dict):
            raise WorkflowValidationError(
                "Workflow JSON root must be an object.",
                code="INVALID_JSON",
            )
        try:
            return cls.model_validate(data)
        except Exception as exc:
            raise WorkflowValidationError(
                f"Workflow definition validation failed: {exc}",
                code="SCHEMA_VALIDATION_ERROR",
            ) from exc

    def canonical_json(self) -> str:
        """Return canonical JSON representation of this definition."""
        return canonical_json(self.model_dump(mode="json"))

    def to_json(self) -> str:
        """Serialize this workflow definition as canonical JSON."""
        return self.canonical_json()

    def definition_hash(self) -> str:
        """Return the SHA-256 hex digest of the canonical workflow definition."""
        return sha256_hex(self.model_dump(mode="json"))


class WorkflowVersion(FrozenContract):
    """Persisted-identity wrapper binding a runtime version ID to an immutable definition.

    Runtime-generated fields (``id``, ``created_at``) live here so they never alter
    ``definition.definition_hash()``.
    """

    id: Identifier
    name: Identifier
    version: SemVer
    definition: WorkflowDefinition
    definition_hash: Sha256Hex
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _verify_definition_binding(self) -> Self:
        expected_hash = self.definition.definition_hash()
        if self.definition_hash != expected_hash:
            raise ValueError(
                f"definition_hash mismatch: expected {expected_hash}, got {self.definition_hash}."
            )
        if self.name != self.definition.name:
            raise ValueError("WorkflowVersion.name must match definition.name.")
        if self.version != self.definition.version:
            raise ValueError("WorkflowVersion.version must match definition.version.")
        return self
