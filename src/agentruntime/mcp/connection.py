"""Managed lifecycle for one local ``stdio`` MCP server subprocess."""

from __future__ import annotations

import asyncio
import contextlib
import os
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import anyio
import httpx2
import mcp.types as mcp_types
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import DEFAULT_INHERITED_ENV_VARS, stdio_client
from mcp.client.streamable_http import streamable_http_client

from agentruntime.mcp.config import MCPServerConfig, build_restricted_env
from agentruntime.mcp.error_mapping import MCPError, classify_mcp_exception
from agentruntime.reliability.errors import ErrorCategory


@dataclass(frozen=True, slots=True)
class MCPConnectionHealth:
    """Snapshot of a managed MCP connection's runtime state."""

    server_id: str
    connected: bool
    protocol_version: str | None
    server_name: str | None
    server_version: str | None
    reconnect_count: int


class MCPConnectionManager:
    """Owns a single local ``stdio`` MCP subprocess connection using the official SDK.

    Guarantees:
    - Launches subprocesses directly (no shell command string interpretation).
    - Restricts inherited environment variables while preserving required OS vars.
    - Bounds connect, request, and shutdown durations.
    - Limits concurrent in-flight requests via an ``asyncio.Semaphore``.
    - Ensures teardown closes owned subprocesses even when initialization fails.
    """

    def __init__(self, config: MCPServerConfig, *, observability: Any | None = None) -> None:
        self._config = config
        self._observability = observability
        self._exit_stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._init_result: mcp_types.InitializeResult | None = None
        self._semaphore = asyncio.Semaphore(config.max_concurrent_requests)
        self._lifecycle_lock = asyncio.Lock()
        self._reconnect_count = 0

    @property
    def config(self) -> MCPServerConfig:
        return self._config

    @property
    def is_connected(self) -> bool:
        return self._session is not None

    @property
    def session(self) -> ClientSession:
        if self._session is None:
            raise MCPError(
                f"MCP server '{self._config.server_id}' is not connected.",
                code="MCP_NOT_CONNECTED",
                category=ErrorCategory.TRANSIENT_TRANSPORT,
                retryable=False,
                outcome_ambiguous=False,
                details={"server_id": self._config.server_id},
            )
        return self._session

    @property
    def request_semaphore(self) -> asyncio.Semaphore:
        return self._semaphore

    def health(self) -> MCPConnectionHealth:
        server_info = self._init_result.server_info if self._init_result is not None else None
        return MCPConnectionHealth(
            server_id=self._config.server_id,
            connected=self._session is not None,
            protocol_version=(
                str(self._init_result.protocol_version) if self._init_result is not None else None
            ),
            server_name=server_info.name if server_info is not None else None,
            server_version=server_info.version if server_info is not None else None,
            reconnect_count=self._reconnect_count,
        )

    async def connect(self) -> MCPConnectionHealth:
        """Launch the trusted stdio MCP subprocess and initialize the protocol session."""
        if not self._config.enabled:
            raise MCPError(
                f"MCP server '{self._config.server_id}' is disabled in configuration.",
                code="MCP_SERVER_DISABLED",
                category=ErrorCategory.VALIDATION_FAILURE,
                retryable=False,
                outcome_ambiguous=False,
                details={"server_id": self._config.server_id},
            )

        async with self._lifecycle_lock:
            if self._session is not None:
                return self.health()
            await self._open_unlocked()
            return self.health()

    async def _open_unlocked(self) -> None:
        stack = AsyncExitStack()
        try:
            if self._config.transport == "streamable_http":
                assert self._config.url is not None
                headers: dict[str, str] | None = None
                if self._config.auth_token_env is not None:
                    token = os.environ.get(self._config.auth_token_env, "")
                    if not token:
                        raise MCPError(
                            f"MCP auth env var '{self._config.auth_token_env}' "
                            f"for server '{self._config.server_id}' is unset or empty.",
                            code="MCP_AUTH_ENV_MISSING",
                            category=ErrorCategory.AUTHENTICATION_FAILURE,
                            retryable=False,
                            outcome_ambiguous=False,
                            details={"server_id": self._config.server_id},
                        )
                    headers = {"Authorization": f"Bearer {token}"}
                timeout = httpx2.Timeout(
                    connect=self._config.connect_timeout_seconds,
                    read=self._config.request_timeout_seconds,
                    write=self._config.request_timeout_seconds,
                    pool=self._config.connect_timeout_seconds,
                )
                http_client = await stack.enter_async_context(
                    httpx2.AsyncClient(headers=headers, timeout=timeout)
                )
                read_stream, write_stream = await stack.enter_async_context(
                    streamable_http_client(
                        self._config.url,
                        http_client=http_client,
                        terminate_on_close=True,
                        max_sse_event_size=self._config.max_sse_event_size,
                    )
                )
            else:
                assert self._config.command is not None
                env = build_restricted_env(
                    self._config,
                    inherited_defaults=tuple(DEFAULT_INHERITED_ENV_VARS),
                )
                params = StdioServerParameters(
                    command=self._config.command,
                    args=list(self._config.args),
                    env=env,
                    cwd=self._config.cwd,
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            with anyio.fail_after(self._config.connect_timeout_seconds):
                init_result = await session.initialize()
            self._exit_stack = stack
            self._session = session
            self._init_result = init_result
        except Exception as exc:
            await self._close_stack(stack)
            raise classify_mcp_exception(
                exc,
                server_id=self._config.server_id,
                operation="connect",
                post_dispatch=False,
            ) from exc

    async def _close_stack(self, stack: AsyncExitStack) -> None:
        with contextlib.suppress(Exception):
            # Best-effort teardown so shutdown errors never mask primary exceptions
            # or leak locks.
            await stack.aclose()

    async def reconnect(self) -> MCPConnectionHealth:
        """Attempt a bounded reconnection after disconnection.

        Callers MUST NOT assume an in-flight tool request failed without side effects
        simply because reconnection succeeded.
        """
        async with self._lifecycle_lock:
            if self._reconnect_count >= self._config.max_reconnect_attempts:
                raise MCPError(
                    f"MCP server '{self._config.server_id}' exceeded max_reconnect_attempts "
                    f"({self._config.max_reconnect_attempts}).",
                    code="MCP_RECONNECT_EXHAUSTED",
                    category=ErrorCategory.TRANSIENT_TRANSPORT,
                    retryable=False,
                    outcome_ambiguous=False,
                    details={
                        "server_id": self._config.server_id,
                        "reconnect_count": self._reconnect_count,
                    },
                )
            old_stack = self._exit_stack
            self._exit_stack = None
            self._session = None
            self._init_result = None
            if old_stack is not None:
                await self._close_stack(old_stack)
            if self._config.reconnect_backoff_seconds > 0:
                await asyncio.sleep(self._config.reconnect_backoff_seconds)
            self._reconnect_count += 1
            await self._open_unlocked()
            return self.health()

    async def close(self) -> None:
        """Gracefully close the MCP session and terminate the owned subprocess."""
        async with self._lifecycle_lock:
            stack = self._exit_stack
            self._exit_stack = None
            self._session = None
            self._init_result = None
            if stack is not None:
                await self._close_stack(stack)

    async def call_tool_raw(
        self,
        remote_name: str,
        arguments: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> mcp_types.CallToolResult:
        """Invoke a remote MCP tool with bounded concurrency and timeout."""
        effective_timeout = (
            min(timeout_seconds, self._config.request_timeout_seconds)
            if timeout_seconds is not None
            else self._config.request_timeout_seconds
        )
        async with self._semaphore:
            session = self.session
            obs = self._observability
            try:
                if obs is not None and obs.config.enabled:
                    with (
                        obs.tracer.span(
                            "agentruntime.mcp.request",
                            attributes={
                                "agentruntime.mcp.server_id": self._config.server_id,
                                "agentruntime.mcp.remote_name": remote_name,
                            },
                        ),
                        anyio.fail_after(effective_timeout),
                    ):
                        raw_result = await session.call_tool(
                            remote_name,
                            arguments,
                            read_timeout_seconds=effective_timeout,
                        )
                else:
                    with anyio.fail_after(effective_timeout):
                        raw_result = await session.call_tool(
                            remote_name,
                            arguments,
                            read_timeout_seconds=effective_timeout,
                        )
            except Exception as exc:
                raise classify_mcp_exception(
                    exc,
                    server_id=self._config.server_id,
                    operation=f"call_tool:{remote_name}",
                    post_dispatch=True,
                ) from exc

        if not isinstance(raw_result, mcp_types.CallToolResult):
            raise MCPError(
                f"MCP tool '{remote_name}' returned unsupported result type "
                f"'{type(raw_result).__name__}'.",
                code="INVALID_OUTPUT_SCHEMA",
                category=ErrorCategory.HANDLER_FAILURE,
                retryable=False,
                outcome_ambiguous=True,
                details={
                    "server_id": self._config.server_id,
                    "tool_name": remote_name,
                    "result_type": type(raw_result).__name__,
                },
            )
        return raw_result
