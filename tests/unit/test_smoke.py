"""Smoke tests for Stage 0 foundation verification."""

from importlib.metadata import version

import pytest

import agentruntime


@pytest.mark.unit
def test_package_imports_and_version_matches_metadata() -> None:
    assert agentruntime.__version__ == version("agentruntime")
    assert agentruntime.__version__ == "0.1.0.dev0"
