"""Normalization of MCP CallToolResult payloads into canonical untrusted JSON data."""

from __future__ import annotations

from typing import Any

import mcp.types as mcp_types

from agentruntime.mcp.error_mapping import MCPError
from agentruntime.models.common import canonical_json
from agentruntime.reliability.errors import ErrorCategory


def normalize_call_tool_result(
    result: mcp_types.CallToolResult,
    *,
    tool_name: str,
    server_id: str,
    max_result_bytes: int,
) -> dict[str, Any]:
    """Convert an MCP ``CallToolResult`` into a canonical JSON dict.

    Supported payloads:
    - ``structured_content`` (validated as canonical JSON)
    - ``TextContent`` blocks (preserved distinctly)

    Unsupported content types (images, audio, embedded resources, resource links) raise
    ``MCPError(code='UNSUPPORTED_MCP_CONTENT')`` instead of being silently dropped or
    automatically fetched.
    """
    text_items: list[str] = []
    for block in result.content:
        if isinstance(block, mcp_types.TextContent):
            text_items.append(block.text)
        else:
            block_type = getattr(block, "type", type(block).__name__)
            raise MCPError(
                f"MCP tool '{tool_name}' returned unsupported content type '{block_type}'. "
                "Automatic resource retrieval and binary content forwarding are disabled.",
                code="UNSUPPORTED_MCP_CONTENT",
                category=ErrorCategory.HANDLER_FAILURE,
                retryable=False,
                outcome_ambiguous=True,
                details={
                    "server_id": server_id,
                    "tool_name": tool_name,
                    "content_type": str(block_type),
                },
            )

    if result.is_error:
        detail_msg = (
            "; ".join(text_items) if text_items else "MCP tool reported an execution error."
        )
        raise MCPError(
            f"MCP tool '{tool_name}' returned error: {detail_msg}",
            code="MCP_TOOL_EXECUTION_ERROR",
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=True,
            details={
                "server_id": server_id,
                "tool_name": tool_name,
                "is_error": True,
                "messages": text_items,
            },
        )

    normalized: dict[str, Any]
    if result.structured_content is not None:
        if not isinstance(result.structured_content, dict):
            raise MCPError(
                f"MCP tool '{tool_name}' returned non-object structured_content.",
                code="INVALID_OUTPUT_SCHEMA",
                category=ErrorCategory.HANDLER_FAILURE,
                retryable=False,
                outcome_ambiguous=True,
                details={"server_id": server_id, "tool_name": tool_name},
            )
        normalized = dict(result.structured_content)
    elif len(text_items) == 1:
        normalized = {"text": text_items[0]}
    elif text_items:
        normalized = {"content": [{"type": "text", "text": t} for t in text_items]}
    else:
        normalized = {}

    if result.meta is not None:
        meta_dict = dict(result.meta)
        correlation = meta_dict.get("correlation_id") or meta_dict.get("requestId")
        if correlation is not None:
            normalized = {"_meta_correlation_id": str(correlation), **normalized}

    try:
        serialized = canonical_json(normalized)
    except (TypeError, ValueError) as exc:
        raise MCPError(
            f"MCP tool '{tool_name}' returned non-JSON-serializable data: {exc}",
            code="INVALID_OUTPUT_SCHEMA",
            category=ErrorCategory.HANDLER_FAILURE,
            retryable=False,
            outcome_ambiguous=True,
            details={"server_id": server_id, "tool_name": tool_name},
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
                "server_id": server_id,
                "tool_name": tool_name,
                "size_bytes": size_bytes,
                "max_bytes": max_result_bytes,
            },
        )

    return normalized
