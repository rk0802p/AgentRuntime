"""Public ``Workflow`` loader and wrapper for the AgentRuntime Python SDK."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.workflow import WorkflowDefinition

MAX_WORKFLOW_FILE_BYTES = 2_097_152  # 2 MiB


class Workflow:
    """Ergonomic wrapper around a validated immutable ``WorkflowDefinition``.

    JSON is the canonical workflow definition format. Safe bounded YAML loading is
    available opt-in via ``Workflow.from_yaml()`` or ``Workflow.from_file(..., allow_yaml=True)``
    when the optional ``agentruntime[yaml]`` extra is installed.
    """

    def __init__(self, definition: WorkflowDefinition) -> None:
        self._definition = definition

    @classmethod
    def from_definition(cls, definition: WorkflowDefinition) -> Workflow:
        return cls(definition)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Workflow:
        return cls(WorkflowDefinition.model_validate(dict(data)))

    @classmethod
    def from_json(cls, raw_json: str) -> Workflow:
        return cls(WorkflowDefinition.from_json(raw_json))

    @classmethod
    def from_yaml(cls, raw_yaml: str) -> Workflow:
        from agentruntime.core.yaml_loader import load_workflow_yaml

        return cls(load_workflow_yaml(raw_yaml))

    @classmethod
    def from_file(cls, path: str | Path, *, allow_yaml: bool = False) -> Workflow:
        file_path = Path(path)
        if not file_path.exists():
            raise WorkflowValidationError(
                f"Workflow file does not exist: '{file_path}'.",
                code="WORKFLOW_FILE_NOT_FOUND",
            )
        suffix = file_path.suffix.lower()
        if suffix in {".yaml", ".yml"}:
            if not allow_yaml:
                raise WorkflowValidationError(
                    "YAML workflow files are disabled by default; pass allow_yaml=True "
                    "or convert to canonical JSON format.",
                    code="UNSUPPORTED_WORKFLOW_FORMAT",
                )
            size = file_path.stat().st_size
            if size > MAX_WORKFLOW_FILE_BYTES:
                raise WorkflowValidationError(
                    "Workflow file exceeds maximum allowed size "
                    f"({MAX_WORKFLOW_FILE_BYTES} bytes).",
                    code="WORKFLOW_FILE_TOO_LARGE",
                )
            return cls.from_yaml(file_path.read_text(encoding="utf-8"))
        size = file_path.stat().st_size
        if size > MAX_WORKFLOW_FILE_BYTES:
            raise WorkflowValidationError(
                f"Workflow file exceeds maximum allowed size ({MAX_WORKFLOW_FILE_BYTES} bytes).",
                code="WORKFLOW_FILE_TOO_LARGE",
            )
        return cls.from_json(file_path.read_text(encoding="utf-8"))

    @property
    def definition(self) -> WorkflowDefinition:
        return self._definition

    @property
    def name(self) -> str:
        return self._definition.name

    @property
    def version(self) -> str:
        return self._definition.version

    def definition_hash(self) -> str:
        return self._definition.definition_hash()

    def canonical_json(self) -> str:
        return self._definition.canonical_json()

    def __repr__(self) -> str:
        return f"Workflow(name={self.name!r}, version={self.version!r})"
