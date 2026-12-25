"""Cycle 22 tests: safe optional YAML workflow loader with strict bounds (IMP-036)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentruntime import Workflow
from agentruntime.core.yaml_loader import load_workflow_yaml
from agentruntime.exceptions import WorkflowValidationError


def test_yaml_matches_json_canonical_definition_and_hash(tmp_path: Path) -> None:
    payload = {
        "name": "yaml_parity",
        "version": "1.2.3",
        "description": "YAML/JSON hash equivalence check.",
        "steps": [
            {
                "id": "s1",
                "type": "function",
                "function": "math.double",
                "inputs": {"x": 21, "flag": True},
                "outputs": ["doubled"],
            },
            {
                "id": "s2",
                "type": "function",
                "function": "math.double",
                "depends_on": [
                    {
                        "step_id": "s1",
                        "when": {"output_key": "doubled", "operator": "eq", "value": 42},
                    }
                ],
                "outputs": ["doubled"],
            },
        ],
    }
    raw_yaml = """
name: yaml_parity
version: 1.2.3
description: YAML/JSON hash equivalence check.
steps:
  - id: s1
    type: function
    function: math.double
    inputs:
      x: 21
      flag: true
    outputs:
      - doubled
  - id: s2
    type: function
    function: math.double
    depends_on:
      - step_id: s1
        when:
          output_key: doubled
          operator: eq
          value: 42
    outputs:
      - doubled
"""
    wf_json = Workflow.from_json(json.dumps(payload))
    wf_yaml = Workflow.from_yaml(raw_yaml)
    assert wf_yaml.canonical_json() == wf_json.canonical_json()
    assert wf_yaml.definition_hash() == wf_json.definition_hash()

    yaml_file = tmp_path / "wf.yaml"
    yaml_file.write_text(raw_yaml, encoding="utf-8")
    # Default remains rejected for backward compatibility.
    with pytest.raises(WorkflowValidationError) as exc_def:
        Workflow.from_file(yaml_file)
    assert exc_def.value.code == "UNSUPPORTED_WORKFLOW_FORMAT"
    # Opt-in allow_yaml=True loads identically.
    assert Workflow.from_file(yaml_file, allow_yaml=True).definition_hash() == (
        wf_json.definition_hash()
    )


def test_yaml_rejects_duplicates_aliases_custom_tags_multidoc_and_bounds() -> None:
    # Duplicate key
    with pytest.raises(WorkflowValidationError) as exc_dup:
        load_workflow_yaml("name: a\nname: b\nversion: 1.0.0\nsteps: []\n")
    assert exc_dup.value.code == "YAML_DUPLICATE_KEY"

    # Billion-laughs / alias expansion
    bomb = """
a: &a ["x", "x"]
b: &b [*a, *a]
"""
    with pytest.raises(WorkflowValidationError) as exc_alias:
        load_workflow_yaml(bomb)
    assert exc_alias.value.code == "YAML_ALIAS_FORBIDDEN"

    # Custom Python object tag
    with pytest.raises(WorkflowValidationError) as exc_tag:
        load_workflow_yaml("name: !!python/object/apply:os.system ['echo hi']\n")
    assert exc_tag.value.code == "YAML_FORBIDDEN_TAG"

    # Non-core timestamp tag
    with pytest.raises(WorkflowValidationError) as exc_ts:
        load_workflow_yaml("name: a\nversion: 1.0.0\nmetadata:\n  d: 2026-12-25\nsteps: []\n")
    assert exc_ts.value.code == "YAML_FORBIDDEN_TAG"

    # Non-string mapping key
    with pytest.raises(WorkflowValidationError) as exc_key:
        load_workflow_yaml("1: bad\n")
    assert exc_key.value.code == "YAML_NON_STRING_KEY"

    # Multi-document YAML
    with pytest.raises(WorkflowValidationError) as exc_multi:
        load_workflow_yaml("name: a\n---\nname: b\n")
    assert exc_multi.value.code == "INVALID_YAML"

    # Non-finite float
    with pytest.raises(WorkflowValidationError) as exc_nan:
        load_workflow_yaml("name: a\nversion: 1.0.0\nmetadata:\n  x: .nan\nsteps: []\n")
    assert exc_nan.value.code == "INVALID_YAML_VALUE"

    # Size cap
    with pytest.raises(WorkflowValidationError) as exc_sz:
        load_workflow_yaml("a: " + ("x" * 2048), max_bytes=256)
    assert exc_sz.value.code == "YAML_TOO_LARGE"

    # Depth cap
    deep = "[" * 40 + "]" * 40
    with pytest.raises(WorkflowValidationError) as exc_dp:
        load_workflow_yaml(deep, max_depth=16)
    assert exc_dp.value.code == "YAML_DEPTH_LIMIT_EXCEEDED"

    # Node cap
    many = "[" + ", ".join("1" for _ in range(50)) + "]"
    with pytest.raises(WorkflowValidationError) as exc_nd:
        load_workflow_yaml(many, max_nodes=10)
    assert exc_nd.value.code == "YAML_NODE_LIMIT_EXCEEDED"
