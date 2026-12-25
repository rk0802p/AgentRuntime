"""Typed trusted runtime and local API configuration models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from agentruntime.observability.config import RecordingPolicy, TelemetryConfig
from agentruntime.security.policies import SecurityPolicy, default_deny_policy

DEFAULT_DATABASE_PATH = Path(".agentruntime") / "runtime.db"


class ApiRole(StrEnum):
    """Explicit role separation for local REST API authorization."""

    READER = "reader"
    EXECUTOR = "executor"
    OPERATOR = "operator"


_ROLE_RANK: dict[ApiRole, int] = {
    ApiRole.READER: 1,
    ApiRole.EXECUTOR: 2,
    ApiRole.OPERATOR: 3,
}


def role_allows(granted: ApiRole, required: ApiRole) -> bool:
    """Return True when ``granted`` satisfies ``required`` privilege level."""
    return _ROLE_RANK[granted] >= _ROLE_RANK[required]


@dataclass(frozen=True, slots=True)
class ApiTokenCredential:
    """Trusted server-side credential mapped to a fixed role and actor identity.

    Tokens are NEVER hardcoded as defaults and MUST NOT be logged.
    """

    token: str
    role: ApiRole
    actor_id: str
    namespace: str = "default"
    enabled: bool = True
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.token or len(self.token) < 16:
            raise ValueError("API token must be at least 16 characters long.")
        if not self.actor_id.strip():
            raise ValueError("actor_id must be non-empty.")
        if not self.namespace.strip():
            raise ValueError("namespace must be non-empty.")
        if self.expires_at is not None and (
            self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None
        ):
            raise ValueError("expires_at must be timezone-aware UTC datetime.")

    def __repr__(self) -> str:
        return (
            f"ApiTokenCredential(actor_id={self.actor_id!r}, "
            f"role={self.role.value!r}, namespace={self.namespace!r}, "
            f"enabled={self.enabled!r}, token='***')"
        )


@dataclass(frozen=True, slots=True)
class ApiConfiguration:
    """Local REST API binding, authentication, and resource-limit configuration."""

    host: str = "127.0.0.1"
    port: int = 8000
    credentials: tuple[ApiTokenCredential, ...] = ()
    allowed_origins: tuple[str, ...] = ()
    max_request_bytes: int = 1_048_576
    max_page_size: int = 200
    allow_workflow_registration: bool = True
    allowed_workflow_names: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not (1 <= self.port <= 65535):
            raise ValueError("port must be between 1 and 65535.")
        if self.max_request_bytes < 1024:
            raise ValueError("max_request_bytes must be >= 1024.")
        if not (1 <= self.max_page_size <= 1000):
            raise ValueError("max_page_size must be between 1 and 1000.")
        seen_tokens: set[str] = set()
        for cred in self.credentials:
            if cred.token in seen_tokens:
                raise ValueError("Duplicate API token configured in ApiConfiguration.")
            seen_tokens.add(cred.token)


@dataclass(frozen=True, slots=True)
class RuntimeConfiguration:
    """Trusted runtime configuration separated from untrusted workflow inputs."""

    database: Path = DEFAULT_DATABASE_PATH
    max_concurrency: int = 4
    max_active_runs: int = 4
    max_tool_concurrency: int | None = None
    security_policy: SecurityPolicy = field(default_factory=default_deny_policy)
    extra_secrets: tuple[str, ...] = ()
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    recording_policy: RecordingPolicy = RecordingPolicy.FULL_STRUCTURED
    read_only: bool = False
    max_page_size: int = 200

    def __post_init__(self) -> None:
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        if self.max_active_runs < 1:
            raise ValueError("max_active_runs must be >= 1.")
        if self.max_tool_concurrency is not None and self.max_tool_concurrency < 1:
            raise ValueError("max_tool_concurrency must be >= 1.")
        if self.max_page_size < 1:
            raise ValueError("max_page_size must be >= 1.")

    def summary(self) -> dict[str, Any]:
        """Return a redacted, JSON-safe summary of runtime configuration."""
        return {
            "database": str(self.database),
            "max_concurrency": self.max_concurrency,
            "max_active_runs": self.max_active_runs,
            "max_tool_concurrency": self.max_tool_concurrency,
            "policy_id": self.security_policy.policy_id,
            "policy_version": self.security_policy.version,
            "telemetry_enabled": self.telemetry.enabled,
            "recording_policy": self.recording_policy.value,
            "read_only": self.read_only,
            "max_page_size": self.max_page_size,
        }
