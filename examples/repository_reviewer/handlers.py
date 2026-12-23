"""Trusted local handlers and least-privilege policy for Repository Review Agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from examples.repository_reviewer.schemas import ReviewReport
from pydantic import ValidationError

from agentruntime.exceptions import PolicyError, WorkflowValidationError
from agentruntime.models.tool import SideEffectCategory
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.security.filesystem import FilesystemGuard
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

DEFAULT_FIXTURE_REPO = Path(__file__).parent / "fixtures" / "sample_repo"


def build_security_policy() -> SecurityPolicy:
    """Least-privilege policy: allow read/validate, require approval for report write."""
    return SecurityPolicy(
        policy_id="repo-reviewer-least-privilege",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-repo-reads",
                handler_names=(
                    "repo.inspect",
                    "repo.get_diff",
                    "repo.read_file",
                    "repo.search",
                    "review.validate",
                ),
                effect=PolicyDecision.ALLOW,
            ),
            PolicyRule(
                id="approve-report-write",
                handler_names=("report.write",),
                effect=PolicyDecision.REQUIRE_APPROVAL,
            ),
        ),
    )


def build_registries(
    *,
    repo_root: Path,
    report_dir: Path,
    invocation_counter: dict[str, int] | None = None,
) -> tuple[FunctionRegistry, ToolRegistry]:
    """Register trusted handlers strictly confined to ``repo_root`` and ``report_dir``."""
    read_guard = FilesystemGuard([repo_root], allow_write=False, max_file_bytes=65_536)
    write_guard = FilesystemGuard([report_dir], allow_write=True, max_file_bytes=65_536)
    counts = invocation_counter if invocation_counter is not None else {}

    def _bump(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1

    def repo_inspect(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("repo.inspect")
        target = read_guard.resolve_and_validate(repo_root)
        if not target.exists() or not target.is_dir():
            raise FileNotFoundError(f"Repository fixture directory not found: {target}")
        files = sorted(
            str(p.relative_to(target)).replace("\\", "/") for p in target.rglob("*") if p.is_file()
        )
        return {"repository": target.name, "files": files, "file_count": len(files)}

    def repo_get_diff(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("repo.get_diff")
        diff_name = str(inp.get("diff_file", "changes.diff"))
        diff_path = read_guard.validate_read_path(diff_name)
        if not diff_path.exists():
            raise FileNotFoundError(f"Diff file not found: {diff_name}")
        return {"diff_file": diff_name, "diff": diff_path.read_text(encoding="utf-8")}

    def repo_read_file(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("repo.read_file")
        rel_path = str(inp["path"])
        target = read_guard.validate_read_path(rel_path)
        if not target.exists():
            raise FileNotFoundError(f"File not found: {rel_path}")
        return {"path": rel_path, "content": target.read_text(encoding="utf-8")}

    def repo_search(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("repo.search")
        needle = str(inp["query"])
        matches: list[dict[str, Any]] = []
        for path in sorted(repo_root.rglob("*")):
            if not path.is_file():
                continue
            read_guard.validate_read_path(path)
            for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if needle in line:
                    matches.append(
                        {
                            "file": str(path.relative_to(repo_root)).replace("\\", "/"),
                            "line": idx,
                            "text": line.strip(),
                        }
                    )
        return {"query": needle, "matches": matches}

    def review_validate(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("review.validate")
        raw_report = (
            inp["review"]
            if "review" in inp
            else {
                "repository": inp.get("repository"),
                "summary": inp.get("summary"),
                "source": inp.get("source"),
                "findings": inp.get("findings", ()),
            }
        )
        try:
            validated = ReviewReport.model_validate(raw_report)
        except ValidationError as exc:
            raise WorkflowValidationError(
                f"Structured review validation failed: {exc}",
                code="INVALID_REVIEW_REPORT",
            ) from exc
        return {
            "valid": True,
            "finding_count": len(validated.findings),
            "report": validated.model_dump(mode="json"),
        }

    def report_write(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("report.write")
        filename = str(inp.get("filename", "review_report.json"))
        if "/" in filename or "\\" in filename:
            raise PolicyError("Report filename must not contain path separators.")
        target = write_guard.resolve_and_validate(filename, for_write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = inp.get("report", {})
        target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return {"written": True, "path": str(target), "bytes": target.stat().st_size}

    fn_reg = FunctionRegistry()
    fn_reg.register("repo.inspect", repo_inspect, side_effect=SideEffectCategory.READ_ONLY)
    fn_reg.register("repo.get_diff", repo_get_diff, side_effect=SideEffectCategory.READ_ONLY)
    fn_reg.register("review.validate", review_validate, side_effect=SideEffectCategory.PURE)

    tool_reg = ToolRegistry()
    tool_reg.register(
        "repo.read_file",
        repo_read_file,
        side_effect=SideEffectCategory.READ_ONLY,
        description="Read a file inside the permitted repository root.",
    )
    tool_reg.register(
        "repo.search",
        repo_search,
        side_effect=SideEffectCategory.READ_ONLY,
        description="Search for text inside the permitted repository root.",
    )
    tool_reg.register(
        "report.write",
        report_write,
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
        description="Write the approved review report into the permitted output directory.",
    )
    return fn_reg, tool_reg


def build_scripted_reviewer_provider() -> MockModelProvider:
    """Deterministic offline provider explicitly labeled as scripted fixture review."""
    scripted_review = {
        "repository": "sample_repo",
        "summary": "Scripted fixture review identifying one missing timeout/input guard.",
        "source": "scripted_fixture_review",
        "findings": [
            {
                "finding_id": "F-001",
                "severity": "medium",
                "file": "app.py",
                "line": 4,
                "description": "Missing input validation and timeout guard in fetch_profile.",
                "evidence": "# Missing input validation and timeout guard in synthetic fixture.",
                "remediation": "Validate user_id before lookup and enforce explicit timeouts.",
            }
        ],
    }
    return MockModelProvider(
        [
            mock_tool_calls_response([("call-read", "repo.read_file", {"path": "app.py"})]),
            mock_final_response(structured_output=scripted_review),
        ],
        name="mock-reviewer",
    )
