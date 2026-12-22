"""Typed, versioned application-level security policy contracts.

AgentRuntime policies enforce an application-level authorization boundary for
trusted registered handlers and provided tools. They are NOT an operating-system
sandbox and cannot prevent arbitrary malicious Python functions from accessing
resources available to the OS user.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_serializer, field_validator, model_validator

from agentruntime.models.common import (
    FrozenContract,
    Identifier,
    SemVer,
    canonical_json,
    deep_freeze,
    deep_thaw,
    sha256_hex,
)
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepType


class PolicyDecision(StrEnum):
    """Deterministic outcome produced by the security policy evaluator."""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


def _freeze_allowed_arg_values(
    value: Mapping[str, tuple[Any, ...]] | Mapping[str, list[Any]],
) -> Mapping[str, tuple[Any, ...]]:
    normalized: dict[str, tuple[Any, ...]] = {}
    for key, allowed in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError("allowed_arg_values keys must be non-empty strings.")
        items = tuple(allowed)
        canonical_json(list(items))
        normalized[key] = items
    frozen: Mapping[str, tuple[Any, ...]] = deep_freeze(normalized)
    return frozen


class PolicyRule(FrozenContract):
    """Single immutable authorization rule matched against a trusted request."""

    id: Identifier
    effect: PolicyDecision
    handler_names: tuple[Identifier, ...] = ()
    handler_versions: tuple[SemVer, ...] = ()
    workflow_names: tuple[Identifier, ...] = ()
    step_types: tuple[StepType, ...] = ()
    side_effects: tuple[SideEffectCategory, ...] = ()
    allowed_arg_values: Mapping[str, tuple[Any, ...]] = Field(default_factory=dict)
    allowed_roots: tuple[str, ...] = ()
    max_argument_bytes: int | None = Field(default=None, ge=1, le=10_485_760)
    max_result_bytes: int | None = Field(default=None, ge=1, le=10_485_760)
    approval_ttl_seconds: float | None = Field(default=None, gt=0.0, le=604_800.0)
    allow_retry_with_approval: bool = False
    reason: str = Field(default="", max_length=1000)

    @field_validator("allowed_arg_values", mode="before")
    @classmethod
    def _validate_allowed_args(cls, value: Mapping[str, Any]) -> Mapping[str, tuple[Any, ...]]:
        if value is None:
            return {}
        return _freeze_allowed_arg_values(value)

    @field_serializer("allowed_arg_values")
    def _serialize_allowed_args(self, value: Mapping[str, tuple[Any, ...]]) -> dict[str, list[Any]]:
        thawed: dict[str, Any] = deep_thaw(value)
        return {k: list(v) for k, v in thawed.items()}


class SecurityPolicy(FrozenContract):
    """Immutable, versioned runtime policy evaluated with default-deny semantics.

    Precedence (deterministic):
    1. Workflow-level tool restrictions (if present and violated -> DENY).
    2. Global argument size limit exceeded -> DENY.
    3. Explicit DENY rules.
    4. Applicable REQUIRE_APPROVAL rules.
    5. Explicit ALLOW rules.
    6. ``default_decision`` (always ``DENY`` by default).
    """

    policy_id: Identifier = "default-policy"
    version: SemVer = "1.0.0"
    rules: tuple[PolicyRule, ...] = ()
    default_decision: PolicyDecision = PolicyDecision.DENY
    max_argument_bytes: int = Field(default=262_144, ge=1, le=10_485_760)
    max_result_bytes: int = Field(default=262_144, ge=1, le=10_485_760)
    max_event_payload_bytes: int = Field(default=262_144, ge=1, le=10_485_760)
    default_approval_ttl_seconds: float = Field(default=3600.0, gt=0.0, le=604_800.0)
    allow_retry_with_approval: bool = False

    @model_validator(mode="after")
    def _check_unique_rule_ids(self) -> Self:
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"Duplicate policy rule id '{rule.id}'.")
            seen.add(rule.id)
        return self

    def policy_hash(self) -> str:
        """Return canonical SHA-256 hash of the policy definition."""
        return sha256_hex(self.model_dump(mode="json"))

    def version_key(self) -> str:
        """Return the canonical policy version key with full SHA-256 fingerprint.

        Format: ``<policy_id>:<version>:<full_sha256_hex>``. Used for all
        security-critical policy binding and comparison checks.
        """
        return f"{self.policy_id}:{self.version}:{self.policy_hash()}"

    def display_version_key(self) -> str:
        """Return a shortened display identifier ``<policy_id>:<version>:<hash[:12]>``."""
        return f"{self.policy_id}:{self.version}:{self.policy_hash()[:12]}"


def default_deny_policy() -> SecurityPolicy:
    """Return the conservative default-deny runtime security policy."""
    return SecurityPolicy(
        policy_id="default-deny",
        version="1.0.0",
        rules=(),
        default_decision=PolicyDecision.DENY,
    )
