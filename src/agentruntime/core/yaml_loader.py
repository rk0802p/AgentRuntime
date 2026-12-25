"""Optional, strictly bounded safe YAML workflow loader.

JSON remains AgentRuntime's authoritative canonical workflow format and hash
representation. This module converts YAML into canonical JSON and validates it
through ``WorkflowDefinition.from_json()`` so equivalent YAML and JSON workflows
always produce identical definitions and SHA-256 hashes.

Hardening controls applied **before** constructing Python objects:
- Raw UTF-8 byte cap (default: ``256 KiB``) checked prior to parsing.
- Single-document enforcement (rejects multi-document streams).
- Aliases and anchors rejected outright (eliminates billion-laughs expansion).
- Node-count cap (default: ``10_000``) and nesting-depth cap (default: ``32``).
- Tag allowlist restricted to JSON-compatible core tags only (rejects
  ``!!python/...``, ``!!binary``, ``!!timestamp``, ``!!set``, ``!!omap``, etc.).
- Duplicate mapping keys and non-string mapping keys rejected at every depth.
- Non-finite floats (``NaN``, ``Infinity``, ``-Infinity``) rejected.
"""

from __future__ import annotations

import json
import math
from typing import Any

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.workflow import WorkflowDefinition

DEFAULT_MAX_YAML_BYTES = 262_144  # 256 KiB
DEFAULT_MAX_YAML_DEPTH = 32
DEFAULT_MAX_YAML_NODES = 10_000

_ALLOWED_SCALAR_TAGS = frozenset(
    {
        "tag:yaml.org,2002:null",
        "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:int",
        "tag:yaml.org,2002:float",
        "tag:yaml.org,2002:str",
    }
)
_ALLOWED_COLLECTION_TAGS = frozenset(
    {
        "tag:yaml.org,2002:map",
        "tag:yaml.org,2002:seq",
    }
)


def _reject_non_finite_floats(obj: Any) -> None:
    if isinstance(obj, float) and not math.isfinite(obj):
        raise WorkflowValidationError(
            f"Non-finite float is not allowed in workflow YAML: {obj}",
            code="INVALID_YAML_VALUE",
        )
    if isinstance(obj, dict):
        for val in obj.values():
            _reject_non_finite_floats(val)
    elif isinstance(obj, list):
        for item in obj:
            _reject_non_finite_floats(item)


def load_workflow_yaml(
    raw_yaml: str,
    *,
    max_bytes: int = DEFAULT_MAX_YAML_BYTES,
    max_depth: int = DEFAULT_MAX_YAML_DEPTH,
    max_nodes: int = DEFAULT_MAX_YAML_NODES,
) -> WorkflowDefinition:
    """Safely parse ``raw_yaml`` and validate it via ``WorkflowDefinition.from_json()``."""
    try:
        import yaml
        from yaml.nodes import MappingNode, ScalarNode, SequenceNode
    except ImportError as exc:  # pragma: no cover - verified when yaml extra is absent
        raise WorkflowValidationError(
            "YAML workflow loading requires the optional 'yaml' extra "
            "(install with 'agentruntime[yaml]').",
            code="YAML_EXTRA_REQUIRED",
        ) from exc

    raw_bytes = raw_yaml.encode("utf-8")
    if len(raw_bytes) > max_bytes:
        raise WorkflowValidationError(
            f"Workflow YAML ({len(raw_bytes)} bytes) exceeds max_bytes={max_bytes}.",
            code="YAML_TOO_LARGE",
            details={"size_bytes": len(raw_bytes), "max_bytes": max_bytes},
        )

    class _BoundedSafeLoader(yaml.SafeLoader):
        pass

    node_count = 0

    def _inspect_node(node: Any, depth: int) -> None:
        nonlocal node_count
        node_count += 1
        if node_count > max_nodes:
            raise WorkflowValidationError(
                f"Workflow YAML exceeds maximum node count ({max_nodes}).",
                code="YAML_NODE_LIMIT_EXCEEDED",
            )
        if depth > max_depth:
            raise WorkflowValidationError(
                f"Workflow YAML exceeds maximum nesting depth ({max_depth}).",
                code="YAML_DEPTH_LIMIT_EXCEEDED",
            )
        if isinstance(node, ScalarNode):
            if node.tag not in _ALLOWED_SCALAR_TAGS:
                raise WorkflowValidationError(
                    f"Unsupported YAML tag '{node.tag}' is forbidden.",
                    code="YAML_FORBIDDEN_TAG",
                )
            return
        if isinstance(node, SequenceNode):
            if node.tag not in _ALLOWED_COLLECTION_TAGS:
                raise WorkflowValidationError(
                    f"Unsupported YAML tag '{node.tag}' is forbidden.",
                    code="YAML_FORBIDDEN_TAG",
                )
            for item in node.value:
                _inspect_node(item, depth + 1)
            return
        if isinstance(node, MappingNode):
            if node.tag not in _ALLOWED_COLLECTION_TAGS:
                raise WorkflowValidationError(
                    f"Unsupported YAML tag '{node.tag}' is forbidden.",
                    code="YAML_FORBIDDEN_TAG",
                )
            for key_node, val_node in node.value:
                _inspect_node(key_node, depth + 1)
                _inspect_node(val_node, depth + 1)
            return
        raise WorkflowValidationError(
            f"Unsupported YAML node type '{type(node).__name__}'.",
            code="YAML_FORBIDDEN_NODE",
        )

    compose_nodes = 0
    compose_depth = 0

    def _compose_node_no_aliases(self: Any, parent: Any, index: Any) -> Any:
        nonlocal compose_nodes, compose_depth
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise WorkflowValidationError(
                f"YAML aliases are forbidden (alias: {event.anchor!r}).",
                code="YAML_ALIAS_FORBIDDEN",
            )
        if getattr(event, "anchor", None) is not None:
            raise WorkflowValidationError(
                f"YAML anchors are forbidden (anchor: {event.anchor!r}).",
                code="YAML_ALIAS_FORBIDDEN",
            )
        compose_nodes += 1
        if compose_nodes > max_nodes:
            raise WorkflowValidationError(
                f"Workflow YAML exceeds maximum node count ({max_nodes}).",
                code="YAML_NODE_LIMIT_EXCEEDED",
            )
        compose_depth += 1
        if compose_depth > max_depth:
            raise WorkflowValidationError(
                f"Workflow YAML exceeds maximum nesting depth ({max_depth}).",
                code="YAML_DEPTH_LIMIT_EXCEEDED",
            )
        try:
            return super(_BoundedSafeLoader, self).compose_node(parent, index)
        finally:
            compose_depth -= 1

    def _construct_strict_mapping(self: Any, node: Any, deep: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key_node, value_node in node.value:
            if key_node.tag != "tag:yaml.org,2002:str":
                raise WorkflowValidationError(
                    f"YAML mapping keys must be strings, got tag '{key_node.tag}'.",
                    code="YAML_NON_STRING_KEY",
                )
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise WorkflowValidationError(
                    f"YAML mapping keys must be strings, got '{type(key).__name__}'.",
                    code="YAML_NON_STRING_KEY",
                )
            if key in result:
                raise WorkflowValidationError(
                    f"Duplicate YAML key is not allowed: {key!r}",
                    code="YAML_DUPLICATE_KEY",
                )
            result[key] = self.construct_object(value_node, deep=deep)
        return result

    _BoundedSafeLoader.compose_node = _compose_node_no_aliases  # type: ignore[method-assign]
    _BoundedSafeLoader.add_constructor(
        "tag:yaml.org,2002:map",
        _construct_strict_mapping,
    )

    loader = _BoundedSafeLoader(raw_yaml)
    try:
        node = loader.get_single_node()
        if node is None:
            raise WorkflowValidationError("Workflow YAML document is empty.", code="INVALID_YAML")
        if getattr(node, "anchor", None):
            raise WorkflowValidationError(
                "YAML anchors are forbidden.",
                code="YAML_ALIAS_FORBIDDEN",
            )
        _inspect_node(node, depth=1)
        data = loader.construct_document(node)
    except WorkflowValidationError:
        raise
    except yaml.composer.ComposerError as exc:
        raise WorkflowValidationError(
            f"Invalid or multi-document YAML workflow: {exc}",
            code="INVALID_YAML",
        ) from exc
    except yaml.YAMLError as exc:
        raise WorkflowValidationError(
            f"Invalid workflow YAML: {exc}",
            code="INVALID_YAML",
        ) from exc
    finally:
        loader.dispose()

    if not isinstance(data, dict):
        raise WorkflowValidationError(
            "Workflow YAML root must be a mapping object.",
            code="INVALID_YAML",
        )
    _reject_non_finite_floats(data)
    canonical_payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
    return WorkflowDefinition.from_json(canonical_payload)
