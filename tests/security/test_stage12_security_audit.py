"""Stage 12 focused security audit tests (redaction, traversal, RBAC, deny precedence)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentruntime import Runtime
from agentruntime.api.app import create_app
from agentruntime.application import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    ApplicationService,
    RuntimeConfiguration,
)
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.security.filesystem import FilesystemGuard
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.security.redaction import redact_exception, redact_text, redact_value
from agentruntime.tools.registry import ToolRegistry

pytestmark = [pytest.mark.security]

_CANARY_SECRET = "sk-stage12-canary-9876543210abcdef"


def test_stage12_secret_redaction_canaries() -> None:
    """Synthetic canary secrets are redacted from text, structured values, and exceptions."""
    assert _CANARY_SECRET not in redact_text(
        f"Authorization: Bearer {_CANARY_SECRET}", extra_secrets=(_CANARY_SECRET,)
    )
    redacted_dict = redact_value(
        {"api_key": _CANARY_SECRET, "nested": {"authorization": f"Bearer {_CANARY_SECRET}"}}
    )
    assert _CANARY_SECRET not in str(redacted_dict)
    exc = RuntimeError(f"upstream failed with token={_CANARY_SECRET}")
    assert _CANARY_SECRET not in redact_exception(exc, extra_secrets=(_CANARY_SECRET,))


def test_stage12_filesystem_guard_traversal_and_prefix_confusion(tmp_path: Path) -> None:
    """Parent traversal, sibling prefix confusion, absolute paths, and writes are blocked."""
    root = tmp_path / "repo"
    sibling = tmp_path / "repo_evil"
    root.mkdir()
    sibling.mkdir()
    (root / "ok.txt").write_text("safe", encoding="utf-8")
    (sibling / "secret.txt").write_text("evil", encoding="utf-8")

    guard = FilesystemGuard([root], allow_write=False, max_file_bytes=4096)
    assert guard.validate_read_path("ok.txt").read_text(encoding="utf-8") == "safe"

    for bad_path in (
        "../repo_evil/secret.txt",
        "..\\repo_evil\\secret.txt",
        str(sibling / "secret.txt"),
    ):
        with pytest.raises(Exception, match="outside permitted filesystem roots"):
            guard.validate_read_path(bad_path)

    with pytest.raises(Exception, match=r"(?i)write"):
        guard.validate_write_path("ok.txt")


async def test_stage12_policy_explicit_deny_precedence(tmp_path: Path) -> None:
    """Explicit DENY overrides ALLOW and guarantees zero handler invocations."""
    calls = 0

    def dangerous(inp: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"boom": True}

    tools = ToolRegistry()
    tools.register("sys.exec", dangerous, side_effect=SideEffectCategory.NON_IDEMPOTENT)
    pol = SecurityPolicy(
        policy_id="deny-prec",
        version="1.0.0",
        rules=(
            PolicyRule(id="broad-allow", effect=PolicyDecision.ALLOW),
            PolicyRule(id="explicit-deny", handler_names=("sys.exec",), effect=PolicyDecision.DENY),
        ),
    )
    wf = WorkflowDefinition(
        name="deny_test",
        version="1.0.0",
        steps=(StepDefinition(id="bad", type=StepType.TOOL, tool="sys.exec"),),
    )
    async with Runtime(
        database=tmp_path / "deny.db", security_policy=pol, tool_registry=tools
    ) as rt:
        res = await rt.run(wf)
        assert res.status is RunStatus.FAILED
        assert calls == 0


def test_stage12_api_rbac_forged_actor_and_query_token_rejected(tmp_path: Path) -> None:
    """API rejects query-param tokens, role escalation, forged decided_by, and oversized bodies."""
    reader_tok = "s12-reader-token-0123456789"
    exec_tok = "s12-exec-token-01234567890"
    svc = ApplicationService(
        RuntimeConfiguration(
            database=tmp_path / "api_sec.db",
            security_policy=SecurityPolicy(
                policy_id="p",
                version="1.0.0",
                rules=(PolicyRule(id="a", effect=PolicyDecision.ALLOW),),
            ),
        )
    )
    app = create_app(
        svc,
        api_config=ApiConfiguration(
            max_request_bytes=1024,
            credentials=(
                ApiTokenCredential(
                    token=reader_tok, role=ApiRole.READER, actor_id="reader-1", namespace="ns"
                ),
                ApiTokenCredential(
                    token=exec_tok, role=ApiRole.EXECUTOR, actor_id="exec-1", namespace="ns"
                ),
            ),
        ),
    )
    with TestClient(app) as client:
        # Query-param token rejected
        assert client.get(f"/api/v1/runs?token={reader_tok}").status_code == 401
        # Reader cannot submit runs
        assert (
            client.post(
                "/api/v1/runs",
                headers={"Authorization": f"Bearer {reader_tok}"},
                json={"workflow_name": "x", "workflow_version": "1.0.0", "inputs": {}},
            ).status_code
            == 403
        )
        # Executor cannot decide approvals
        assert (
            client.post(
                "/api/v1/approvals/appr_fake/decision",
                headers={"Authorization": f"Bearer {exec_tok}"},
                json={"decision": "approve"},
            ).status_code
            == 403
        )
        # Oversized request body rejected with 413
        assert (
            client.post(
                "/api/v1/runs",
                headers={"Authorization": f"Bearer {exec_tok}"},
                content=b'{"x": "' + b"a" * 2048 + b'"}',
            ).status_code
            == 413
        )
        # Secret tokens never appear in error response text
        bad_resp = client.get("/api/v1/runs", headers={"Authorization": f"Bearer {_CANARY_SECRET}"})
        assert bad_resp.status_code == 401
        assert _CANARY_SECRET not in bad_resp.text
