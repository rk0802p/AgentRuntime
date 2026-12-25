"""Typed configuration models for trusted local MCP servers and tool registrations."""

from __future__ import annotations

import os
import re
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from agentruntime.models.common import FrozenContract, sha256_hex
from agentruntime.models.tool import SideEffectCategory

_SERVER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_REMOTE_TOOL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def namespaced_tool_name(server_id: str, remote_name: str) -> str:
    """Build a collision-free namespaced identifier: ``mcp.<server_id>.<remote_name>``."""
    if not _SERVER_ID_RE.match(server_id):
        raise ValueError(
            f"Invalid MCP server_id '{server_id}'. Must match {_SERVER_ID_RE.pattern}."
        )
    if not _REMOTE_TOOL_RE.match(remote_name):
        raise ValueError(
            f"Invalid MCP remote tool name '{remote_name}'. Must match {_REMOTE_TOOL_RE.pattern}."
        )
    return f"mcp.{server_id}.{remote_name}"


class MCPServerConfig(FrozenContract):
    """Explicit trusted configuration for one MCP server (``stdio`` or ``streamable_http``).

    - ``stdio``: shell command strings are forbidden; ``command`` must be an explicit
      executable path and ``args`` an explicit argument tuple.
    - ``streamable_http``: defaults to loopback hosts only unless explicit
      ``allowed_hosts`` are configured; non-loopback endpoints require ``https://``;
      bearer credentials are loaded at connect time from ``auth_token_env`` and
      never embedded in config fingerprints or logs.
    """

    server_id: str = Field(min_length=1, max_length=64)
    transport: Literal["stdio", "streamable_http"] = "stdio"
    command: str | None = Field(default=None, min_length=1, max_length=1024)
    args: tuple[str, ...] = ()
    cwd: str | None = Field(default=None, max_length=1024)
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    allowed_hosts: tuple[str, ...] = ()
    auth_token_env: str | None = Field(default=None, min_length=1, max_length=128)
    max_sse_event_size: int = Field(default=1_048_576, ge=1024, le=16_777_216)
    enabled: bool = True
    allowed_tools: tuple[str, ...] = ()
    env_allowlist: tuple[str, ...] = ()
    extra_env: dict[str, str] = Field(default_factory=dict)
    connect_timeout_seconds: float = Field(default=10.0, gt=0.0, le=120.0)
    request_timeout_seconds: float = Field(default=15.0, gt=0.0, le=300.0)
    shutdown_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    max_concurrent_requests: int = Field(default=2, ge=1, le=16)
    max_discovered_tools: int = Field(default=64, ge=1, le=512)
    max_schema_bytes: int = Field(default=65_536, ge=256, le=1_048_576)
    max_result_bytes: int = Field(default=65_536, ge=256, le=4_194_304)
    max_reconnect_attempts: int = Field(default=1, ge=0, le=5)
    reconnect_backoff_seconds: float = Field(default=0.2, ge=0.0, le=10.0)

    @field_validator("server_id")
    @classmethod
    def _check_server_id(cls, value: str) -> str:
        if not _SERVER_ID_RE.match(value):
            raise ValueError(
                f"Invalid MCP server_id '{value}'. Must match {_SERVER_ID_RE.pattern}."
            )
        return value

    @field_validator("command", mode="before")
    @classmethod
    def _check_command(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ValueError("MCP server command must not contain control characters.")
        if value.strip() != value:
            raise ValueError("MCP server command must not have leading/trailing whitespace.")
        return value

    @field_validator("cwd", mode="before")
    @classmethod
    def _check_cwd(cls, value: Any) -> Any:
        if value is None or not isinstance(value, str):
            return value
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ValueError("MCP server cwd must not contain control characters.")
        if value.strip() != value:
            raise ValueError("MCP server cwd must not have leading/trailing whitespace.")
        return value

    @field_validator("args")
    @classmethod
    def _check_args(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for arg in value:
            if "\x00" in arg:
                raise ValueError("MCP server args must not contain null bytes.")
        return value

    @field_validator("allowed_tools")
    @classmethod
    def _check_allowed_tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for tool in value:
            if not _REMOTE_TOOL_RE.match(tool):
                raise ValueError(f"Invalid allowed tool name '{tool}'.")
        return value

    @field_validator("env_allowlist")
    @classmethod
    def _check_env_allowlist(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            if not _ENV_KEY_RE.match(name):
                raise ValueError(f"Invalid environment variable name '{name}'.")
        return value

    @field_validator("extra_env")
    @classmethod
    def _check_extra_env(cls, value: dict[str, str]) -> dict[str, str]:
        for key, val in value.items():
            if not _ENV_KEY_RE.match(key):
                raise ValueError(f"Invalid environment variable name '{key}'.")
            if "\x00" in val:
                raise ValueError(f"Environment variable '{key}' value contains null byte.")
        return value

    @field_validator("url", mode="before")
    @classmethod
    def _check_url_raw(cls, value: Any) -> Any:
        if value is None or not isinstance(value, str):
            return value
        if "\x00" in value or "\n" in value or "\r" in value:
            raise ValueError("MCP server url must not contain control characters.")
        if value.strip() != value:
            raise ValueError("MCP server url must not have leading/trailing whitespace.")
        return value

    @field_validator("auth_token_env")
    @classmethod
    def _check_auth_token_env(cls, value: str | None) -> str | None:
        if value is not None and not _ENV_KEY_RE.match(value):
            raise ValueError(f"Invalid auth_token_env variable name '{value}'.")
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def _check_allowed_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for host in value:
            if not host or "*" in host or "/" in host or ":" in host.strip("[]"):
                raise ValueError(
                    f"Invalid allowed_hosts entry '{host}': supply exact hostnames only."
                )
        return value

    @model_validator(mode="after")
    def _validate_transport_fields(self) -> Self:
        if self.transport == "stdio":
            if not self.command:
                raise ValueError("stdio MCP server requires 'command'.")
            if self.url is not None:
                raise ValueError("stdio MCP server cannot specify 'url'.")
            if self.auth_token_env is not None:
                raise ValueError("stdio MCP server cannot specify 'auth_token_env'.")
            return self

        # streamable_http validation
        if not self.url:
            raise ValueError("streamable_http MCP server requires 'url'.")
        if self.command is not None:
            raise ValueError("streamable_http MCP server cannot specify 'command'.")
        parsed = urlsplit(self.url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("streamable_http URL scheme must be 'http' or 'https'.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("streamable_http URL must not embed credentials.")
        if parsed.fragment:
            raise ValueError("streamable_http URL must not contain a fragment.")
        hostname = (parsed.hostname or "").lower()
        if not hostname:
            raise ValueError("streamable_http URL must include a hostname.")
        is_loopback = hostname in _LOOPBACK_HOSTS
        if parsed.scheme == "http" and not is_loopback:
            raise ValueError(
                "Plaintext 'http://' MCP URLs are permitted for loopback hosts only; "
                "use 'https://' for remote endpoints."
            )
        if not is_loopback:
            allow_lower = {h.lower() for h in self.allowed_hosts}
            if hostname not in allow_lower:
                raise ValueError(f"Remote MCP host '{hostname}' is not listed in allowed_hosts.")
        return self

    def config_fingerprint(self) -> str:
        """Canonical fingerprint of server launch/endpoint identity (excludes secrets)."""
        if self.transport == "streamable_http":
            return sha256_hex(
                {
                    "server_id": self.server_id,
                    "transport": self.transport,
                    "url": self.url,
                    "allowed_hosts": list(self.allowed_hosts),
                }
            )
        return sha256_hex(
            {
                "server_id": self.server_id,
                "transport": self.transport,
                "command": self.command,
                "args": list(self.args),
                "cwd": self.cwd,
            }
        )


class MCPToolTrustConfig(FrozenContract):
    """Trusted local operator configuration authorizing exposure of one MCP tool.

    Self-reported MCP annotations (e.g. ``readOnlyHint``, ``idempotentHint``) NEVER
    override this trusted local classification.
    """

    server_id: str = Field(min_length=1, max_length=64)
    remote_name: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    side_effect: SideEffectCategory = SideEffectCategory.NON_IDEMPOTENT
    version: str = Field(default="1.0.0", min_length=1, max_length=64)
    supports_idempotency_key: bool = False
    idempotency_param_name: str = Field(default="idempotency_key", min_length=1, max_length=64)
    description_override: str | None = Field(default=None, max_length=2000)

    @field_validator("server_id")
    @classmethod
    def _check_server_id(cls, value: str) -> str:
        if not _SERVER_ID_RE.match(value):
            raise ValueError(f"Invalid server_id '{value}'.")
        return value

    @field_validator("remote_name")
    @classmethod
    def _check_remote_name(cls, value: str) -> str:
        if not _REMOTE_TOOL_RE.match(value):
            raise ValueError(f"Invalid remote_name '{value}'.")
        return value

    @property
    def namespaced_name(self) -> str:
        return namespaced_tool_name(self.server_id, self.remote_name)


def build_restricted_env(
    config: MCPServerConfig,
    *,
    inherited_defaults: tuple[str, ...],
) -> dict[str, str]:
    """Construct a minimal subprocess environment preserving required OS vars.

    Note: restricting inherited environment variables reduces accidental credential
    leakage but is NOT a complete OS security sandbox.
    """
    allowed_keys: set[str] = {k.upper() for k in inherited_defaults}
    allowed_keys.update(k.upper() for k in config.env_allowlist)

    env: dict[str, str] = {}
    for key, val in os.environ.items():
        if key.upper() in allowed_keys:
            env[key] = val
    for key, val in config.extra_env.items():
        env[key] = val
    return env
