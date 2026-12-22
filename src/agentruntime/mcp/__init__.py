"""Model Context Protocol (MCP) integration for AgentRuntime (Stage 8)."""

from agentruntime.mcp.client import MCPClient
from agentruntime.mcp.config import (
    MCPServerConfig,
    MCPToolTrustConfig,
    build_restricted_env,
    namespaced_tool_name,
)
from agentruntime.mcp.connection import MCPConnectionHealth, MCPConnectionManager
from agentruntime.mcp.discovery import (
    DiscoveredMCPTool,
    DiscoveryResult,
    RejectedMCPTool,
    discover_mcp_tools,
    verify_tool_compatibility,
)
from agentruntime.mcp.error_mapping import MCPError, classify_mcp_exception
from agentruntime.mcp.registry_adapter import register_trusted_mcp_tool
from agentruntime.mcp.result_normalization import normalize_call_tool_result
from agentruntime.mcp.schema_validation import (
    compute_tool_definition_fingerprint,
    validate_mcp_input,
    validate_mcp_output,
    validate_mcp_schema,
)
from agentruntime.mcp.server import create_management_server

__all__ = [
    "DiscoveredMCPTool",
    "DiscoveryResult",
    "MCPClient",
    "MCPConnectionHealth",
    "MCPConnectionManager",
    "MCPError",
    "MCPServerConfig",
    "MCPToolTrustConfig",
    "RejectedMCPTool",
    "build_restricted_env",
    "classify_mcp_exception",
    "compute_tool_definition_fingerprint",
    "create_management_server",
    "discover_mcp_tools",
    "namespaced_tool_name",
    "normalize_call_tool_result",
    "register_trusted_mcp_tool",
    "validate_mcp_input",
    "validate_mcp_output",
    "validate_mcp_schema",
    "verify_tool_compatibility",
]
