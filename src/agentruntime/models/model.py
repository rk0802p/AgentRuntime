"""Model provider request and response contracts."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_validator, model_validator

from agentruntime.models.common import FrozenContract, Identifier, canonical_json


def _check_json_dict(value: dict[str, Any]) -> dict[str, Any]:
    canonical_json(value)
    return value


class MessageRole(StrEnum):
    """Normalized conversation roles across model providers."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ModelMessage(FrozenContract):
    """Single message in a provider-independent conversation context."""

    role: MessageRole
    content: str | None = None
    tool_call_id: Identifier | None = None
    name: Identifier | None = None


class ToolSchemaRef(FrozenContract):
    """Tool schema exposed to a model provider (no side-effect authority)."""

    name: Identifier
    description: str = Field(default="", max_length=2000)
    input_schema: dict[str, Any]

    @field_validator("input_schema")
    @classmethod
    def _schema_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_json_dict(value)


class TokenUsage(FrozenContract):
    """Token usage reported by a provider.

    Unknown usage is represented explicitly with ``known=False`` and ``None``
    fields rather than silently recording ``0``.
    """

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    known: bool = True

    @model_validator(mode="after")
    def _validate_known_semantics(self) -> Self:
        if not self.known:
            if (
                self.input_tokens is not None
                or self.output_tokens is not None
                or self.total_tokens is not None
            ):
                raise ValueError("Unknown TokenUsage (known=False) must have None token counts.")
        elif self.input_tokens is None and self.output_tokens is None and self.total_tokens is None:
            raise ValueError("Known TokenUsage (known=True) must report at least one token count.")
        return self

    @classmethod
    def unknown(cls) -> TokenUsage:
        """Construct an explicit unknown-usage marker."""
        return cls(known=False)


class ToolCallRequest(FrozenContract):
    """Single tool-call request emitted by a model response."""

    call_id: Identifier
    tool_name: Identifier
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("arguments")
    @classmethod
    def _args_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _check_json_dict(value)


class ModelStopReason(StrEnum):
    """Normalized reason a model invocation terminated."""

    FINAL = "final"
    TOOL_CALLS = "tool_calls"
    MAX_TOKENS = "max_tokens"
    STOP_SEQUENCE = "stop_sequence"
    ERROR = "error"


class ModelRequest(FrozenContract):
    """Provider-independent request contract for model generation."""

    request_id: Identifier
    model: Identifier
    messages: tuple[ModelMessage, ...] = Field(min_length=1)
    tools: tuple[ToolSchemaRef, ...] = ()
    response_schema: dict[str, Any] | None = None
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=600.0)
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    provider_options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("response_schema", "provider_options")
    @classmethod
    def _dicts_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return _check_json_dict(value)


class ModelResponse(FrozenContract):
    """Normalized response contract supporting final answers and multiple tool calls."""

    request_id: Identifier
    provider_request_id: str | None = Field(default=None, max_length=256)
    stop_reason: ModelStopReason
    content: str | None = None
    structured_output: dict[str, Any] | None = None
    tool_calls: tuple[ToolCallRequest, ...] = ()
    usage: TokenUsage = Field(default_factory=TokenUsage.unknown)
    error_code: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=2000)

    @field_validator("structured_output")
    @classmethod
    def _structured_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return _check_json_dict(value)

    @model_validator(mode="after")
    def _validate_stop_reason(self) -> Self:
        if self.stop_reason is ModelStopReason.TOOL_CALLS and not self.tool_calls:
            raise ValueError("TOOL_CALLS stop_reason requires at least one tool call.")
        if self.stop_reason is ModelStopReason.ERROR and self.error_code is None:
            raise ValueError("ERROR stop_reason requires error_code.")
        if self.stop_reason is not ModelStopReason.ERROR and self.error_code is not None:
            raise ValueError("Non-ERROR stop_reason cannot include error_code.")
        return self
