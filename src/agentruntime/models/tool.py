"""Tool definition, invocation, and result contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_validator, model_validator

from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    SemVer,
    Sha256Hex,
    UtcDatetime,
    canonical_json,
    sha256_hex,
)


class SideEffectCategory(StrEnum):
    """Trusted developer-configured side-effect classification for a tool."""

    PURE = "pure"
    READ_ONLY = "read_only"
    IDEMPOTENT = "idempotent"
    RECONCILABLE = "reconcilable"
    NON_IDEMPOTENT = "non_idempotent"


def _check_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    canonical_json(value)
    return value


class ToolDefinition(FrozenContract):
    """Trusted tool registration metadata and schemas.

    ``side_effect`` must come from trusted runtime configuration—never from
    model responses or untrusted external tool annotations.
    """

    name: Identifier
    version: SemVer
    description: str = Field(default="", max_length=2000)
    side_effect: SideEffectCategory
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] = Field(default_factory=dict)
    max_output_bytes: int = Field(default=65_536, ge=1, le=10_485_760)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=3_600.0)

    @field_validator("input_schema", "output_schema")
    @classmethod
    def _schemas_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_json_dict(value)


class ToolInvocation(FrozenContract):
    """Request to invoke a specific versioned tool with canonicalized arguments."""

    invocation_id: Identifier
    run_id: Identifier
    step_run_id: Identifier
    attempt_id: Identifier
    logical_operation_id: Identifier
    tool_name: Identifier
    tool_version: SemVer
    arguments: dict[str, Any] = Field(default_factory=dict)
    argument_hash: Sha256Hex
    requested_at: UtcDatetime

    @field_validator("arguments")
    @classmethod
    def _args_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_json_dict(value)

    @model_validator(mode="after")
    def _verify_argument_hash(self) -> Self:
        expected = sha256_hex(self.arguments)
        if self.argument_hash != expected:
            raise ValueError(f"argument_hash mismatch: expected {expected}.")
        return self

    @classmethod
    def create(
        cls,
        *,
        invocation_id: str,
        run_id: str,
        step_run_id: str,
        attempt_id: str,
        logical_operation_id: str,
        tool_name: str,
        tool_version: str,
        arguments: dict[str, Any],
        requested_at: UtcDatetime,
    ) -> ToolInvocation:
        """Create a tool invocation with its canonical argument hash computed."""
        return cls(
            invocation_id=invocation_id,
            run_id=run_id,
            step_run_id=step_run_id,
            attempt_id=attempt_id,
            logical_operation_id=logical_operation_id,
            tool_name=tool_name,
            tool_version=tool_version,
            arguments=arguments,
            argument_hash=sha256_hex(arguments),
            requested_at=requested_at,
        )


class ToolResult(FrozenContract):
    """Normalized outcome returned from a tool invocation."""

    invocation_id: Identifier
    logical_operation_id: Identifier
    succeeded: bool
    output: dict[str, Any] | None = None
    error_code: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)
    completed_at: UtcDatetime

    @field_validator("output")
    @classmethod
    def _output_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return _check_json_dict(value)

    @model_validator(mode="after")
    def _validate_outcome_consistency(self) -> Self:
        if self.succeeded:
            if self.error_code is not None or self.error_message is not None:
                raise ValueError("Succeeded ToolResult cannot carry error_code or error_message.")
        elif self.error_code is None:
            raise ValueError("Failed ToolResult must include error_code.")
        return self
