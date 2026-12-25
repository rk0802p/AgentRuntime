"""Deterministic security policy evaluator with explicit precedence rules."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agentruntime.models.common import canonical_json
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepType
from agentruntime.security.filesystem import FilesystemGuard
from agentruntime.security.permissions import serialized_json_bytes
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """Trusted runtime-constructed request evaluated against ``SecurityPolicy``.

    All fields (especially ``handler_name``, ``handler_version``, and
    ``side_effect``) MUST originate from trusted registry metadata, never from
    untrusted workflow inputs, model outputs, or tool responses.
    """

    workflow_name: str
    step_id: str
    step_type: StepType
    handler_name: str
    handler_version: str
    side_effect: SideEffectCategory
    arguments: Mapping[str, Any]
    argument_hash: str
    workflow_allowed_tools: tuple[str, ...] = ()
    is_retry: bool = False


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """Outcome returned by ``PolicyEvaluator.evaluate``."""

    decision: PolicyDecision
    rule_id: str | None
    reason: str
    policy_id: str
    policy_version: str
    policy_hash: str
    approval_ttl_seconds: float
    max_result_bytes: int
    allow_retry_with_approval: bool


_PATH_ARGUMENT_KEYS: frozenset[str] = frozenset(
    {
        "path",
        "file_path",
        "destination",
        "dest",
        "target_path",
        "source",
        "source_path",
        "src",
        "target",
        "filename",
        "dir",
        "directory",
        "output_path",
        "input_path",
    }
)


class _PathInspectionDepthError(Exception):
    """Raised when argument nesting exceeds safe ``allowed_roots`` inspection depth."""


def _iter_path_arguments(value: Any, *, depth: int = 0, max_depth: int = 16) -> list[str]:
    """Collect string values bound to path-like keys, including nested mappings/lists.

    Raises ``_PathInspectionDepthError`` if nesting exceeds ``max_depth`` so
    ``allowed_roots`` checks fail closed instead of silently skipping deep paths.
    """
    if depth > max_depth:
        raise _PathInspectionDepthError(f"Argument nesting depth exceeded max_depth={max_depth}.")
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and key.strip().lower() in _PATH_ARGUMENT_KEYS:
                if isinstance(item, str):
                    found.append(item)
                elif isinstance(item, (list, tuple)):
                    found.extend(x for x in item if isinstance(x, str))
            if isinstance(item, (Mapping, list, tuple)):
                found.extend(_iter_path_arguments(item, depth=depth + 1, max_depth=max_depth))
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, (Mapping, list, tuple)):
                found.extend(_iter_path_arguments(item, depth=depth + 1, max_depth=max_depth))
    return found


def _rule_matches(rule: PolicyRule, request: AuthorizationRequest) -> bool:
    if rule.handler_names and request.handler_name not in rule.handler_names:
        return False
    if rule.handler_versions and request.handler_version not in rule.handler_versions:
        return False
    if rule.workflow_names and request.workflow_name not in rule.workflow_names:
        return False
    if rule.step_types and request.step_type not in rule.step_types:
        return False
    if rule.side_effects and request.side_effect not in rule.side_effects:
        return False
    if rule.allowed_arg_values:
        for arg_key, allowed_values in rule.allowed_arg_values.items():
            if arg_key not in request.arguments:
                return False
            actual_canonical = canonical_json(request.arguments[arg_key])
            if not any(canonical_json(item) == actual_canonical for item in allowed_values):
                return False
    if rule.max_argument_bytes is not None:
        try:
            arg_bytes = serialized_json_bytes(dict(request.arguments))
        except (TypeError, ValueError):
            return False
        if arg_bytes > rule.max_argument_bytes:
            return False
    if rule.allowed_roots:
        # Any path-like argument (top-level or nested) must resolve inside allowed_roots.
        # _PathInspectionDepthError propagates out of _rule_matches so evaluate() fails
        # closed instead of silently skipping a DENY/REQUIRE_APPROVAL rule.
        path_args = _iter_path_arguments(request.arguments)
        guard = FilesystemGuard(rule.allowed_roots, allow_write=True)
        for path_arg in path_args:
            try:
                guard.resolve_and_validate(path_arg, for_write=True)
            except Exception:
                return False
    return True


class PolicyEvaluator:
    """Evaluates ``AuthorizationRequest`` against an immutable ``SecurityPolicy``.

    Precedence:
    1. Workflow-level tool restriction (if non-empty and violated -> DENY).
    2. Global argument size limit exceeded -> DENY.
    3. Explicit ``DENY`` rules.
    4. Applicable ``REQUIRE_APPROVAL`` rules.
    5. Explicit ``ALLOW`` rules.
    6. ``policy.default_decision`` (``DENY`` by default).
    """

    def __init__(self, policy: SecurityPolicy) -> None:
        self.policy = policy
        self._policy_hash = policy.policy_hash()
        self._version_key = policy.version_key()

    def evaluate(self, request: AuthorizationRequest) -> EvaluationResult:
        """Evaluate ``request`` deterministically without side effects."""
        base_ttl = self.policy.default_approval_ttl_seconds
        base_max_result = self.policy.max_result_bytes
        base_retry = self.policy.allow_retry_with_approval

        # 1. Workflow-level tool restriction (may only restrict, never grant).
        if (
            request.workflow_allowed_tools
            and request.step_type is StepType.TOOL
            and request.handler_name not in request.workflow_allowed_tools
        ):
            return EvaluationResult(
                decision=PolicyDecision.DENY,
                rule_id="workflow.allowed_tools",
                reason=(
                    f"Tool '{request.handler_name}' is not in workflow allowed_tools "
                    f"{list(request.workflow_allowed_tools)}."
                ),
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=base_ttl,
                max_result_bytes=base_max_result,
                allow_retry_with_approval=False,
            )

        # 2. Global argument canonical JSON and size validation.
        try:
            arg_bytes = serialized_json_bytes(dict(request.arguments))
        except (TypeError, ValueError) as exc:
            return EvaluationResult(
                decision=PolicyDecision.DENY,
                rule_id="global.invalid_arguments",
                reason=f"Arguments are not valid canonical JSON: {exc}",
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=base_ttl,
                max_result_bytes=base_max_result,
                allow_retry_with_approval=False,
            )

        if arg_bytes > self.policy.max_argument_bytes:
            return EvaluationResult(
                decision=PolicyDecision.DENY,
                rule_id="global.max_argument_bytes",
                reason=(
                    f"Arguments size ({arg_bytes} bytes) exceeds policy limit "
                    f"({self.policy.max_argument_bytes} bytes)."
                ),
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=base_ttl,
                max_result_bytes=base_max_result,
                allow_retry_with_approval=False,
            )

        deny_match: PolicyRule | None = None
        approval_match: PolicyRule | None = None
        allow_match: PolicyRule | None = None

        try:
            for rule in self.policy.rules:
                if not _rule_matches(rule, request):
                    continue
                if rule.effect is PolicyDecision.DENY and deny_match is None:
                    deny_match = rule
                elif rule.effect is PolicyDecision.REQUIRE_APPROVAL and approval_match is None:
                    approval_match = rule
                elif rule.effect is PolicyDecision.ALLOW and allow_match is None:
                    allow_match = rule
        except _PathInspectionDepthError as exc:
            return EvaluationResult(
                decision=PolicyDecision.DENY,
                rule_id="global.path_inspection_depth",
                reason=f"Arguments could not be safely inspected for allowed_roots: {exc}",
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=base_ttl,
                max_result_bytes=base_max_result,
                allow_retry_with_approval=False,
            )

        # 3. Explicit DENY wins over everything.
        if deny_match is not None:
            return EvaluationResult(
                decision=PolicyDecision.DENY,
                rule_id=deny_match.id,
                reason=deny_match.reason or f"Denied by policy rule '{deny_match.id}'.",
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=base_ttl,
                max_result_bytes=(
                    min(base_max_result, deny_match.max_result_bytes)
                    if deny_match.max_result_bytes is not None
                    else base_max_result
                ),
                allow_retry_with_approval=False,
            )

        # 4. REQUIRE_APPROVAL overrides automatic ALLOW.
        if approval_match is not None:
            ttl = (
                approval_match.approval_ttl_seconds
                if approval_match.approval_ttl_seconds is not None
                else base_ttl
            )
            max_res = (
                min(base_max_result, approval_match.max_result_bytes)
                if approval_match.max_result_bytes is not None
                else base_max_result
            )
            return EvaluationResult(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                rule_id=approval_match.id,
                reason=(
                    approval_match.reason
                    or f"Human approval required by policy rule '{approval_match.id}'."
                ),
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=ttl,
                max_result_bytes=max_res,
                allow_retry_with_approval=(base_retry or approval_match.allow_retry_with_approval),
            )

        # 5. Explicit ALLOW.
        if allow_match is not None:
            max_res = (
                min(base_max_result, allow_match.max_result_bytes)
                if allow_match.max_result_bytes is not None
                else base_max_result
            )
            return EvaluationResult(
                decision=PolicyDecision.ALLOW,
                rule_id=allow_match.id,
                reason=allow_match.reason or f"Allowed by policy rule '{allow_match.id}'.",
                policy_id=self.policy.policy_id,
                policy_version=self._version_key,
                policy_hash=self._policy_hash,
                approval_ttl_seconds=base_ttl,
                max_result_bytes=max_res,
                allow_retry_with_approval=base_retry or allow_match.allow_retry_with_approval,
            )

        # 6. Default deny.
        return EvaluationResult(
            decision=self.policy.default_decision,
            rule_id="policy.default",
            reason=f"No matching rule; default policy decision '{self.policy.default_decision}'.",
            policy_id=self.policy.policy_id,
            policy_version=self._version_key,
            policy_hash=self._policy_hash,
            approval_ttl_seconds=base_ttl,
            max_result_bytes=base_max_result,
            allow_retry_with_approval=False,
        )
