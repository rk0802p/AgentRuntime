"""High-level local ``stdio`` MCP client facade built on the official MCP SDK."""

from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType
from typing import Any

from agentruntime.mcp.config import MCPServerConfig
from agentruntime.mcp.connection import MCPConnectionHealth, MCPConnectionManager
from agentruntime.mcp.discovery import DiscoveredMCPTool, DiscoveryResult, discover_mcp_tools
from agentruntime.mcp.result_normalization import normalize_call_tool_result
from agentruntime.mcp.schema_validation import validate_mcp_input, validate_mcp_output


class MCPClient:
    """Client interface for connecting to one trusted local MCP server subprocess."""

    def __init__(self, config: MCPServerConfig, *, observability: Any | None = None) -> None:
        self._config = config
        self._conn = MCPConnectionManager(config, observability=observability)
        self._discovered: dict[str, DiscoveredMCPTool] = {}

    @property
    def config(self) -> MCPServerConfig:
        return self._config

    @property
    def server_id(self) -> str:
        return self._config.server_id

    @property
    def is_connected(self) -> bool:
        return self._conn.is_connected

    async def __aenter__(self) -> MCPClient:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def connect(self) -> MCPConnectionHealth:
        return await self._conn.connect()

    async def reconnect(self) -> MCPConnectionHealth:
        return await self._conn.reconnect()

    async def close(self) -> None:
        await self._conn.close()

    def health(self) -> MCPConnectionHealth:
        return self._conn.health()

    async def discover_tools(self) -> DiscoveryResult:
        """Discover and validate tools advertised by the connected MCP server."""
        result = await discover_mcp_tools(self._conn.session, self._config)
        self._discovered = {t.remote_name: t for t in result.tools}
        return result

    def get_discovered_tool(self, remote_name: str) -> DiscoveredMCPTool | None:
        return self._discovered.get(remote_name)

    async def call_tool(
        self,
        *,
        remote_name: str,
        arguments: Mapping[str, Any],
        input_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Validate arguments, invoke the MCP tool, normalize and validate output."""
        ns_name = f"mcp.{self._config.server_id}.{remote_name}"
        args_dict = dict(arguments)
        if input_schema is not None:
            validate_mcp_input(
                args_dict,
                input_schema,
                tool_name=ns_name,
                max_schema_bytes=self._config.max_schema_bytes,
            )

        raw_result = await self._conn.call_tool_raw(
            remote_name,
            args_dict,
            timeout_seconds=timeout_seconds,
        )
        normalized = normalize_call_tool_result(
            raw_result,
            tool_name=ns_name,
            server_id=self._config.server_id,
            max_result_bytes=self._config.max_result_bytes,
        )
        validate_mcp_output(
            normalized,
            output_schema,
            tool_name=ns_name,
            max_result_bytes=self._config.max_result_bytes,
            max_schema_bytes=self._config.max_schema_bytes,
        )
        return normalized
