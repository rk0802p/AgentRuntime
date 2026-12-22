"""MCP tool discovery with pagination, schema validation, and change detection."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import mcp.types as mcp_types
from mcp import ClientSession

from agentruntime.mcp.config import MCPServerConfig, namespaced_tool_name
from agentruntime.mcp.error_mapping import MCPError, classify_mcp_exception
from agentruntime.mcp.schema_validation import (
    compute_tool_definition_fingerprint,
    validate_mcp_schema,
)
from agentruntime.models.common import utc_now
from agentruntime.reliability.errors import ErrorCategory


@dataclass(frozen=True, slots=True)
class DiscoveredMCPTool:
    """Normalized metadata captured from an MCP server's ``tools/list`` response.

    Discovery alone does NOT authorize execution.
    """

    server_id: str
    remote_name: str
    namespaced_name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    annotations: dict[str, Any]
    discovered_at: datetime
    definition_fingerprint: str
    server_config_fingerprint: str


@dataclass(frozen=True, slots=True)
class RejectedMCPTool:
    """Metadata for a discovered tool rejected due to invalid/unsupported schema or limits."""

    server_id: str
    remote_name: str
    code: str
    reason: str


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    """Combined outcome of discovering tools from one MCP server."""

    server_id: str
    tools: tuple[DiscoveredMCPTool, ...]
    rejected: tuple[RejectedMCPTool, ...]
    discovered_at: datetime


async def discover_mcp_tools(
    session: ClientSession,
    config: MCPServerConfig,
    *,
    now: datetime | None = None,
) -> DiscoveryResult:
    """Discover tools using cursor pagination while enforcing count and schema limits."""
    discovered_at = now if now is not None else utc_now()
    server_fp = config.config_fingerprint()
    tools: list[DiscoveredMCPTool] = []
    rejected: list[RejectedMCPTool] = []
    seen_names: set[str] = set()
    cursor: str | None = None
    pages = 0
    max_pages = 32

    while True:
        pages += 1
        if pages > max_pages:
            raise MCPError(
                f"MCP tool discovery exceeded pagination limit ({max_pages} pages) "
                f"on server '{config.server_id}'.",
                code="MCP_DISCOVERY_LIMIT_EXCEEDED",
                category=ErrorCategory.HANDLER_FAILURE,
                retryable=False,
                outcome_ambiguous=False,
                details={"server_id": config.server_id, "max_pages": max_pages},
            )
        try:
            params = mcp_types.PaginatedRequestParams(cursor=cursor) if cursor else None
            page = await session.list_tools(params=params)
        except Exception as exc:
            raise classify_mcp_exception(
                exc,
                server_id=config.server_id,
                operation="list_tools",
                post_dispatch=False,
            ) from exc

        for raw_tool in page.tools:
            if len(tools) + len(rejected) >= config.max_discovered_tools:
                raise MCPError(
                    f"MCP server '{config.server_id}' exceeded max_discovered_tools "
                    f"({config.max_discovered_tools}).",
                    code="MCP_DISCOVERY_LIMIT_EXCEEDED",
                    category=ErrorCategory.HANDLER_FAILURE,
                    retryable=False,
                    outcome_ambiguous=False,
                    details={
                        "server_id": config.server_id,
                        "max_discovered_tools": config.max_discovered_tools,
                    },
                )
            remote_name = raw_tool.name
            if remote_name in seen_names:
                rejected.append(
                    RejectedMCPTool(
                        server_id=config.server_id,
                        remote_name=remote_name,
                        code="DUPLICATE_REMOTE_TOOL",
                        reason=f"Duplicate remote tool name '{remote_name}' returned by server.",
                    )
                )
                continue
            seen_names.add(remote_name)

            try:
                ns_name = namespaced_tool_name(config.server_id, remote_name)
            except ValueError as exc:
                rejected.append(
                    RejectedMCPTool(
                        server_id=config.server_id,
                        remote_name=remote_name,
                        code="INVALID_TOOL_NAME",
                        reason=str(exc),
                    )
                )
                continue

            input_schema: dict[str, Any] = dict(raw_tool.input_schema or {"type": "object"})
            output_schema: dict[str, Any] | None = (
                dict(raw_tool.output_schema) if raw_tool.output_schema is not None else None
            )
            try:
                validate_mcp_schema(
                    input_schema,
                    max_schema_bytes=config.max_schema_bytes,
                    tool_name=ns_name,
                )
                if output_schema is not None:
                    validate_mcp_schema(
                        output_schema,
                        max_schema_bytes=config.max_schema_bytes,
                        tool_name=ns_name,
                    )
            except MCPError as exc:
                rejected.append(
                    RejectedMCPTool(
                        server_id=config.server_id,
                        remote_name=remote_name,
                        code=exc.code,
                        reason=exc.message,
                    )
                )
                continue

            description = (raw_tool.description or "")[:2000]
            annotations: dict[str, Any] = {}
            if raw_tool.annotations is not None:
                annotations = raw_tool.annotations.model_dump(mode="json", exclude_none=True)

            fp = compute_tool_definition_fingerprint(
                server_config_fingerprint=server_fp,
                remote_name=remote_name,
                description=description,
                input_schema=input_schema,
                output_schema=output_schema,
            )
            tools.append(
                DiscoveredMCPTool(
                    server_id=config.server_id,
                    remote_name=remote_name,
                    namespaced_name=ns_name,
                    description=description,
                    input_schema=input_schema,
                    output_schema=output_schema,
                    annotations=annotations,
                    discovered_at=discovered_at,
                    definition_fingerprint=fp,
                    server_config_fingerprint=server_fp,
                )
            )

        next_cursor = getattr(page, "next_cursor", None)
        if not next_cursor:
            break
        cursor = str(next_cursor)

    return DiscoveryResult(
        server_id=config.server_id,
        tools=tuple(tools),
        rejected=tuple(rejected),
        discovered_at=discovered_at,
    )


def verify_tool_compatibility(
    *,
    expected_fingerprint: str,
    expected_server_fingerprint: str,
    current_tool: DiscoveredMCPTool,
    current_config: MCPServerConfig,
) -> None:
    """Fail closed if a server configuration or tool definition changed incompatibly."""
    if current_config.config_fingerprint() != expected_server_fingerprint:
        raise MCPError(
            f"MCP server '{current_config.server_id}' configuration changed since tool "
            f"'{current_tool.namespaced_name}' was registered. Rediscovery and explicit "
            "reconfiguration are required.",
            code="MCP_SERVER_CONFIG_CHANGED",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
            details={"tool_name": current_tool.namespaced_name},
        )
    if current_tool.definition_fingerprint != expected_fingerprint:
        raise MCPError(
            f"MCP tool '{current_tool.namespaced_name}' definition changed since registration. "
            "Rediscovery and re-approval are required.",
            code="MCP_TOOL_SCHEMA_CHANGED",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
            details={
                "tool_name": current_tool.namespaced_name,
                "expected_fingerprint": expected_fingerprint,
                "actual_fingerprint": current_tool.definition_fingerprint,
            },
        )


def is_annotation_only_hint(annotations: Mapping[str, Any]) -> bool:
    """Documented helper clarifying MCP annotations are untrusted informational hints."""
    return bool(annotations)
