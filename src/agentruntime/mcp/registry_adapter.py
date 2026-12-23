"""Adapter registering trusted MCP tools into the existing runtime ``ToolRegistry``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentruntime.mcp.client import MCPClient
from agentruntime.mcp.config import MCPToolTrustConfig
from agentruntime.mcp.discovery import DiscoveredMCPTool, verify_tool_compatibility
from agentruntime.mcp.error_mapping import MCPError
from agentruntime.mcp.schema_validation import validate_mcp_input
from agentruntime.reliability.errors import ErrorCategory
from agentruntime.tools.registry import HandlerExecutionError, RegisteredTool, ToolRegistry


def _schema_accepts_property(schema: Mapping[str, Any], prop_name: str) -> bool:
    props = schema.get("properties")
    return isinstance(props, Mapping) and prop_name in props


def register_trusted_mcp_tool(
    tool_registry: ToolRegistry,
    *,
    client: MCPClient,
    discovered: DiscoveredMCPTool,
    trust_config: MCPToolTrustConfig,
    expected_fingerprint: str | None = None,
    expected_server_fingerprint: str | None = None,
) -> RegisteredTool:
    """Register one explicitly approved MCP tool into ``tool_registry``.

    Authorization, policy evaluation, human approval gates, budgets, retries, and
    operation ledger persistence all run through the existing runtime dispatcher —
    no MCP-specific execution engine exists.
    """
    if not trust_config.enabled:
        raise MCPError(
            f"Trusted config disables MCP tool '{trust_config.namespaced_name}'.",
            code="MCP_TOOL_DISABLED",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
        )
    if discovered.server_id != trust_config.server_id or (
        discovered.remote_name != trust_config.remote_name
    ):
        raise MCPError(
            f"MCP trust config ({trust_config.namespaced_name}) does not match discovered "
            f"tool ({discovered.namespaced_name}).",
            code="MCP_TOOL_IDENTITY_MISMATCH",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
        )
    if client.config.allowed_tools and discovered.remote_name not in client.config.allowed_tools:
        raise MCPError(
            f"MCP tool '{discovered.remote_name}' is not in server '{client.server_id}' "
            "allowed_tools list.",
            code="MCP_TOOL_NOT_ALLOWED",
            category=ErrorCategory.PERMISSION_DENIED,
            retryable=False,
            outcome_ambiguous=False,
        )

    approved_fp = expected_fingerprint or discovered.definition_fingerprint
    approved_server_fp = expected_server_fingerprint or discovered.server_config_fingerprint
    verify_tool_compatibility(
        expected_fingerprint=approved_fp,
        expected_server_fingerprint=approved_server_fp,
        current_tool=discovered,
        current_config=client.config,
    )

    if trust_config.supports_idempotency_key and not _schema_accepts_property(
        discovered.input_schema, trust_config.idempotency_param_name
    ):
        raise MCPError(
            f"MCP tool '{discovered.namespaced_name}' is configured with "
            f"supports_idempotency_key=True, but its input schema does not declare "
            f"property '{trust_config.idempotency_param_name}'.",
            code="MCP_IDEMPOTENCY_SCHEMA_MISMATCH",
            category=ErrorCategory.VALIDATION_FAILURE,
            retryable=False,
            outcome_ambiguous=False,
        )

    ns_name = discovered.namespaced_name
    version_with_fp = f"{trust_config.version}-{approved_fp}"
    description = (
        trust_config.description_override
        if trust_config.description_override is not None
        else discovered.description
    )
    input_schema = dict(discovered.input_schema)
    output_schema = dict(discovered.output_schema) if discovered.output_schema is not None else None

    async def _mcp_tool_handler(arguments: dict[str, Any]) -> dict[str, Any]:
        # Verify the currently discovered tool on the client has not drifted incompatibly.
        current = client.get_discovered_tool(discovered.remote_name)
        if current is not None:
            try:
                verify_tool_compatibility(
                    expected_fingerprint=approved_fp,
                    expected_server_fingerprint=approved_server_fp,
                    current_tool=current,
                    current_config=client.config,
                )
            except MCPError as exc:
                raise HandlerExecutionError(
                    exc.message,
                    code=exc.code,
                    details=exc.details,
                ) from exc

        try:
            validate_mcp_input(
                arguments,
                input_schema,
                tool_name=ns_name,
                max_schema_bytes=client.config.max_schema_bytes,
            )
        except MCPError as exc:
            raise HandlerExecutionError(
                exc.message,
                code=exc.code,
                details=exc.details,
            ) from exc

        try:
            return await client.call_tool(
                remote_name=discovered.remote_name,
                arguments=arguments,
                input_schema=None,  # already validated above
                output_schema=output_schema,
            )
        except MCPError as exc:
            raise HandlerExecutionError(
                exc.message,
                code=exc.code,
                details={
                    **exc.details,
                    "category": exc.category.value,
                    "retryable": exc.retryable,
                    "outcome_ambiguous": exc.outcome_ambiguous,
                },
            ) from exc

    return tool_registry.register(
        ns_name,
        _mcp_tool_handler,
        side_effect=trust_config.side_effect,
        version=version_with_fp,
        description=description,
        idempotency_param_name=(
            trust_config.idempotency_param_name if trust_config.supports_idempotency_key else None
        ),
    )
