"""Cycle 20 tests: optional Streamable HTTP MCP transport against local fixture (IMP-034)."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from typing import Any

import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from agentruntime.mcp.config import MCPServerConfig
from agentruntime.mcp.connection import MCPConnectionManager
from agentruntime.mcp.error_mapping import MCPError

_EXPECTED_TOKEN = "mcp-local-test-token-1234567890"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _BearerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Response:
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {_EXPECTED_TOKEN}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)  # type: ignore[no-any-return]


@pytest.fixture
def local_mcp_http_url() -> Any:
    port = _free_port()
    mcp_srv = MCPServer("local-http-fixture")

    @mcp_srv.tool()
    async def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    @mcp_srv.tool()
    async def slow_op(seconds: float = 2.0) -> str:
        """Sleep briefly to test post-dispatch timeouts."""
        await asyncio.sleep(seconds)
        return "done"

    inner_app = mcp_srv.streamable_http_app()
    assert isinstance(inner_app, Starlette)
    inner_app.add_middleware(_BearerMiddleware)

    config = uvicorn.Config(
        inner_app,
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            server.should_exit = True
            raise TimeoutError("Local MCP HTTP fixture failed to start.")
        time.sleep(0.02)

    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_streamable_http_config_validation_and_secret_safety() -> None:
    # Rejects remote plaintext http
    with pytest.raises(ValueError, match="https"):
        MCPServerConfig(
            server_id="remote",
            transport="streamable_http",
            url="http://example.com/mcp",
            allowed_hosts=("example.com",),
        )
    # Rejects non-allowlisted remote https host
    with pytest.raises(ValueError, match="allowed_hosts"):
        MCPServerConfig(
            server_id="remote",
            transport="streamable_http",
            url="https://example.com/mcp",
        )
    # Rejects embedded credentials & fragments
    with pytest.raises(ValueError, match="credentials"):
        MCPServerConfig(
            server_id="local",
            transport="streamable_http",
            url="http://user:pass@127.0.0.1:8080/mcp",
        )
    with pytest.raises(ValueError, match="fragment"):
        MCPServerConfig(
            server_id="local",
            transport="streamable_http",
            url="http://127.0.0.1:8080/mcp#frag",
        )
    # Rejects mixing command and url
    with pytest.raises(ValueError, match="command"):
        MCPServerConfig(
            server_id="local",
            transport="streamable_http",
            url="http://127.0.0.1:8080/mcp",
            command="python",
        )
    # Accepts allowlisted https endpoint and omits auth env name/secret from fingerprint
    cfg = MCPServerConfig(
        server_id="remote",
        transport="streamable_http",
        url="https://mcp.example.com/v1",
        allowed_hosts=("mcp.example.com",),
        auth_token_env="MY_MCP_TOKEN",
    )
    assert len(cfg.config_fingerprint()) == 64


@pytest.mark.asyncio
async def test_streamable_http_connect_discover_call_reconnect_and_close(
    local_mcp_http_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AR_MCP_HTTP_TOKEN", _EXPECTED_TOKEN)
    cfg = MCPServerConfig(
        server_id="http-fix",
        transport="streamable_http",
        url=local_mcp_http_url,
        auth_token_env="AR_MCP_HTTP_TOKEN",
        request_timeout_seconds=5.0,
        max_reconnect_attempts=1,
        reconnect_backoff_seconds=0.0,
    )
    mgr = MCPConnectionManager(cfg)
    try:
        health = await mgr.connect()
        assert health.connected is True
        assert health.server_name == "local-http-fixture"

        tools_res = await mgr.session.list_tools()
        tool_names = {t.name for t in tools_res.tools}
        assert {"add", "slow_op"}.issubset(tool_names)

        call_res = await mgr.call_tool_raw("add", {"a": 19, "b": 23})
        assert call_res.is_error is False
        joined = " ".join(str(getattr(c, "text", "")) for c in call_res.content)
        assert "42" in joined

        re_health = await mgr.reconnect()
        assert re_health.connected is True
        assert re_health.reconnect_count == 1
    finally:
        await mgr.close()
    assert mgr.is_connected is False


@pytest.mark.asyncio
async def test_streamable_http_auth_failures_and_timeout_ambiguity(
    local_mcp_http_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Missing env var
    monkeypatch.delenv("AR_MCP_MISSING_TOKEN", raising=False)
    mgr_missing = MCPConnectionManager(
        MCPServerConfig(
            server_id="http-miss",
            transport="streamable_http",
            url=local_mcp_http_url,
            auth_token_env="AR_MCP_MISSING_TOKEN",
        )
    )
    with pytest.raises(MCPError) as exc_miss:
        await mgr_missing.connect()
    assert exc_miss.value.code == "MCP_AUTH_ENV_MISSING"

    # 2. Invalid bearer token rejected cleanly (HTTP 401 -> no secret leak)
    bad_secret = "wrong-token-value-do-not-expose"
    monkeypatch.setenv("AR_MCP_BAD_TOKEN", bad_secret)
    mgr_bad = MCPConnectionManager(
        MCPServerConfig(
            server_id="http-bad",
            transport="streamable_http",
            url=local_mcp_http_url,
            auth_token_env="AR_MCP_BAD_TOKEN",
            connect_timeout_seconds=5.0,
        )
    )
    with pytest.raises(MCPError) as exc_bad:
        await mgr_bad.connect()
    assert bad_secret not in exc_bad.value.message
    assert exc_bad.value.outcome_ambiguous is False

    # 3. Post-dispatch timeout maps to ambiguous outcome
    monkeypatch.setenv("AR_MCP_HTTP_TOKEN", _EXPECTED_TOKEN)
    mgr_slow = MCPConnectionManager(
        MCPServerConfig(
            server_id="http-slow",
            transport="streamable_http",
            url=local_mcp_http_url,
            auth_token_env="AR_MCP_HTTP_TOKEN",
            request_timeout_seconds=0.25,
        )
    )
    try:
        await mgr_slow.connect()
        with pytest.raises(MCPError) as exc_to:
            await mgr_slow.call_tool_raw("slow_op", {"seconds": 3.0})
        assert exc_to.value.outcome_ambiguous is True
    finally:
        await mgr_slow.close()
