"""Workflow definition, versioning, budget, and retry contracts."""

from __future__ import annotations

import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_serializer, field_validator, model_serializer, model_validator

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
    deep_freeze,
    deep_thaw,
    reject_duplicate_json_keys,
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
    """Bounded retry configuration for a step.

    ``max_attempts`` includes the initial dispatch as well as all retry and
    recovery attempts.
    """

    max_attempts: int = Field(default=1, ge=1, le=20)
    initial_delay_seconds: float = Field(default=1.0, ge=0.0, le=3600.0)
    max_delay_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    backoff_multiplier: float = Field(default=2.0, ge=1.0, le=10.0)
    jitter_ratio: float = Field(default=0.1, ge=0.0, le=1.0)
    attempt_timeout_seconds: float | None = Field(default=None, gt=0.0, le=86400.0)
    operation_timeout_seconds: float | None = Field(default=None, gt=0.0, le=86400.0)
    retryable_categories: tuple[str, ...] | None = None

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


class ConditionOperator(StrEnum):
    """Supported deterministic branch-condition operators (no dynamic eval)."""

    EQ = "eq"
    NEQ = "neq"
    IN = "in"
    TRUTHY = "truthy"
    FALSY = "falsy"


class JoinPolicy(StrEnum):
    """Explicit fan-in dependency contract for steps with multiple upstream dependencies."""

    ALL_SUCCEEDED = "all_succeeded"
    ALL_SETTLED = "all_settled"


class BranchCondition(FrozenContract):
    """Typed, canonical-JSON-validated predicate evaluated against an upstream step output."""

    output_key: OutputKey
    operator: ConditionOperator = ConditionOperator.EQ
    value: Any = None

    @field_validator("value", mode="after")
    @classmethod
    def _value_must_be_canonical_json(cls, value: Any) -> Any:
        canonical_json(value)
        return deep_freeze(value)

    @field_serializer("value")
    def _serialize_value(self, value: Any) -> Any:
        return deep_thaw(value)

    @model_validator(mode="after")
    def _validate_operator_value(self) -> Self:
        if self.operator is ConditionOperator.IN and not isinstance(self.value, (list, tuple)):
            raise ValueError("BranchCondition operator 'in' requires 'value' to be a list.")
        return self

    def evaluate(self, upstream_outputs: Mapping[str, Any]) -> bool:
        """Deterministically evaluate this predicate against ``upstream_outputs``."""
        if self.output_key not in upstream_outputs:
            return False
        actual = upstream_outputs[self.output_key]
        if self.operator is ConditionOperator.TRUTHY:
            return bool(actual)
        if self.operator is ConditionOperator.FALSY:
            return not bool(actual)
        actual_canonical = canonical_json(actual)
        if self.operator is ConditionOperator.EQ:
            return actual_canonical == canonical_json(deep_thaw(self.value))
        if self.operator is ConditionOperator.NEQ:
            return actual_canonical != canonical_json(deep_thaw(self.value))
        # ConditionOperator.IN
        return any(actual_canonical == canonical_json(deep_thaw(item)) for item in self.value)


class StepDependency(FrozenContract):
    """Explicit dependency edge pointing to an upstream step."""

    step_id: StepId
    required_output: OutputKey | None = None
    when: BranchCondition | None = None

    @model_serializer(mode="wrap")
    def _serialize_omitting_none_when(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("when") is None:
            data.pop("when", None)
        return data


class OutputRef(FrozenContract):
    """Reference binding a step input key to an upstream step's declared output."""

    step_id: StepId
    output_key: OutputKey


def _validate_and_freeze_json_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    # Round-trip through canonical_json to reject non-JSON values and NaN/Inf,
    # then deep-freeze so nested dicts/lists cannot mutate hashes or definitions.
    canonical_json(value)
    frozen: Mapping[str, Any] = deep_freeze(value)
    return frozen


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
    inputs: Mapping[str, Any] = Field(default_factory=dict, validate_default=True)
    input_refs: Mapping[str, OutputRef] = Field(default_factory=dict, validate_default=True)
    outputs: tuple[OutputKey, ...] = ()
    join_policy: JoinPolicy = JoinPolicy.ALL_SUCCEEDED
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=86400.0)
    approval: ApprovalRequirement = ApprovalRequirement.NONE

    @model_serializer(mode="wrap")
    def _serialize_omitting_default_join_policy(self, handler: Any) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("join_policy") == JoinPolicy.ALL_SUCCEEDED.value:
            data.pop("join_policy", None)
        return data

    @field_validator("inputs", mode="after")
    @classmethod
    def _inputs_must_be_canonical_json(cls, value: Mapping[str, Any]) -> Mapping[str, Any]:
        return _validate_and_freeze_json_mapping(value)

    @field_validator("input_refs", mode="after")
    @classmethod
    def _freeze_input_refs(cls, value: Mapping[str, OutputRef]) -> Mapping[str, OutputRef]:
        frozen: Mapping[str, OutputRef] = deep_freeze(value)
        return frozen

    @field_serializer("inputs")
    def _serialize_inputs(self, value: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = deep_thaw(value)
        return result

    @field_serializer("input_refs")
    def _serialize_input_refs(self, value: Mapping[str, OutputRef]) -> dict[str, dict[str, str]]:
        return {str(k): v.model_dump(mode="json") for k, v in value.items()}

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
    metadata: Mapping[str, Any] = Field(default_factory=dict, validate_default=True)

    @field_validator("metadata", mode="after")
    @classmethod
    def _metadata_must_be_canonical_json(cls, value: Mapping[str, Any]) -> Mapping[str, Any]:
        return _validate_and_freeze_json_mapping(value)

    @field_serializer("metadata")
    def _serialize_metadata(self, value: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = deep_thaw(value)
        return result

    @classmethod
    def from_json(cls, raw: str) -> WorkflowDefinition:
        """Parse and strictly validate a workflow definition from a JSON string.

        Rejects non-standard JSON constants (``NaN``, ``Infinity``), duplicate keys
        at any nesting level, unknown fields, and unexpected string-to-number/bool
        type coercion.
        """
        try:
            data = json.loads(
                raw,
                parse_constant=reject_json_constant,
                object_pairs_hook=reject_duplicate_json_keys,
            )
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
            return cls.model_validate_json(raw, strict=True)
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
