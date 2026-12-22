"""MCP schema validation and canonical tool definition fingerprinting.

Reuses the bounded, offline-safe JSON Schema validator in
``agentruntime.core.schema_validation`` (Draft 2020-12 and Draft-07 only; remote
``$ref``/``$id`` blocked; unsupported keywords and cycles rejected; size/depth/node
limits enforced).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentruntime.core.schema_validation import (
    DEFAULT_MAX_SCHEMA_BYTES,
    SUPPORTED_SCHEMA_DIALECTS,
    SchemaLimits,
    SchemaValidationError,
    compile_json_schema,
    validate_json_value,
)
from agentruntime.mcp.error_mapping import MCPError
from agentruntime.models.common import canonical_json, sha256_hex
from agentruntime.reliability.errors import ErrorCategory

__all__ = [
    "SUPPORTED_SCHEMA_DIALECTS",
    "SchemaLimits",
    "SchemaValidationError",
    "compute_tool_definition_fingerprint",
    "validate_mcp_input",
    "validate_mcp_output",
    "validate_mcp_schema",
]


def validate_mcp_schema(
    schema: Mapping[str, Any],
    *,
    max_schema_bytes: int = DEFAULT_MAX_SCHEMA_BYTES,
    tool_name: str,
) -> None:
    """Validate an untrusted MCP input/output JSON Schema before trusting it."""
    limits = SchemaLimits(max_schema_bytes=max_schema_bytes)
    try:
        compile_json_schema(schema, limits=limits)
    except SchemaValidationError as exc:
        raise MCPError(
            f"MCP tool '{tool_name}' has invalid or unsupported schema: {exc.message}",
            code=exc.code,
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
            details={"tool_name": tool_name, **exc.details},
        ) from exc


def validate_mcp_input(
    arguments: Mapping[str, Any],
    input_schema: Mapping[str, Any],
    *,
    tool_name: str,
    max_schema_bytes: int = DEFAULT_MAX_SCHEMA_BYTES,
) -> None:
    """Validate arguments against an approved MCP tool input schema before dispatch."""
    limits = SchemaLimits(max_schema_bytes=max_schema_bytes)
    try:
        errors = validate_json_value(dict(arguments), input_schema, limits=limits)
    except SchemaValidationError as exc:
        raise MCPError(
            f"MCP tool '{tool_name}' input schema rejected: {exc.message}",
            code=exc.code,
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
            details={"tool_name": tool_name, **exc.details},
        ) from exc
    if errors:
        raise MCPError(
            f"Invalid arguments for MCP tool '{tool_name}': {'; '.join(errors)}",
            code="INVALID_INPUT_SCHEMA",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
            details={"tool_name": tool_name, "errors": errors},
        )


def validate_mcp_output(
    value: Any,
    output_schema: Mapping[str, Any] | None,
    *,
    tool_name: str,
    max_result_bytes: int,
    max_schema_bytes: int = DEFAULT_MAX_SCHEMA_BYTES,
) -> None:
    """Validate normalized MCP tool output against its schema (when present) and size limit."""
    try:
        serialized = canonical_json(value)
    except (TypeError, ValueError) as exc:
        raise MCPError(
            f"MCP tool '{tool_name}' returned non-JSON-serializable result: {exc}",
            code="INVALID_OUTPUT_SCHEMA",
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=True,
            details={"tool_name": tool_name},
        ) from exc

    size_bytes = len(serialized.encode("utf-8"))
    if size_bytes > max_result_bytes:
        raise MCPError(
            f"MCP tool '{tool_name}' result size ({size_bytes} bytes) exceeds limit "
            f"({max_result_bytes} bytes).",
            code="RESULT_SIZE_EXCEEDED",
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=True,
            details={
                "tool_name": tool_name,
                "size_bytes": size_bytes,
                "max_bytes": max_result_bytes,
            },
        )

    if output_schema is None:
        return

    limits = SchemaLimits(
        max_schema_bytes=max_schema_bytes,
        max_value_bytes=max_result_bytes,
    )
    try:
        errors = validate_json_value(value, output_schema, limits=limits)
    except SchemaValidationError as exc:
        raise MCPError(
            f"MCP tool '{tool_name}' output schema rejected: {exc.message}",
            code=exc.code,
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=True,
            details={"tool_name": tool_name, **exc.details},
        ) from exc
    if errors:
        raise MCPError(
            f"MCP tool '{tool_name}' returned output failing schema validation: "
            f"{'; '.join(errors)}",
            code="INVALID_OUTPUT_SCHEMA",
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=True,
            details={"tool_name": tool_name, "errors": errors},
        )


def compute_tool_definition_fingerprint(
    *,
    server_config_fingerprint: str,
    remote_name: str,
    description: str,
    input_schema: Mapping[str, Any],
    output_schema: Mapping[str, Any] | None,
) -> str:
    """Compute a canonical SHA-256 fingerprint for an MCP tool definition.

    Note: metadata fingerprints detect changes in declared server configuration,
    schemas, and descriptions, but cannot cryptographically prove an external server's
    executable implementation has remained unchanged.
    """
    return sha256_hex(
        {
            "server_config_fingerprint": server_config_fingerprint,
            "remote_name": remote_name,
            "description": description,
            "input_schema": dict(input_schema),
            "output_schema": dict(output_schema) if output_schema is not None else None,
        }
    )
