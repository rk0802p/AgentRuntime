"""Focused Stage 14C backend API regression tests (auth/me, approvals filter, resume ID, RBAC)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agentruntime.api.app import create_app
from agentruntime.application import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    ApplicationService,
    RuntimeConfiguration,
)
from agentruntime.models import StepDefinition, StepType, WorkflowDefinition
from agentruntime.security import PolicyDecision, PolicyRule, SecurityPolicy

pytestmark = [pytest.mark.integration]

_READER = "reader-stage14c-0123456789abcdef"
_EXECUTOR = "executor-stage14c-0123456789abcdef"
_OPERATOR = "operator-stage14c-0123456789abcdef"


def _make_client(tmp_path: Path) -> TestClient:
    policy = SecurityPolicy(
        policy_id="stage14c-policy",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="approve-sensitive",
                handler_names=("action.sensitive",),
                effect=PolicyDecision.REQUIRE_APPROVAL,
            ),
            PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),
        ),
    )
    svc = ApplicationService(
        RuntimeConfiguration(database=tmp_path / "stage14c.db", security_policy=policy)
    )
    svc.functions.register("math.double", lambda inp: {"doubled": int(inp.get("x", 1)) * 2})
    svc.functions.register("action.sensitive", lambda inp: {"done": inp.get("msg", "ok")})
    api_cfg = ApiConfiguration(
        credentials=(
            ApiTokenCredential(token=_READER, role=ApiRole.READER, actor_id="alice-reader"),
            ApiTokenCredential(token=_EXECUTOR, role=ApiRole.EXECUTOR, actor_id="bob-executor"),
            ApiTokenCredential(token=_OPERATOR, role=ApiRole.OPERATOR, actor_id="carol-operator"),
        )
    )
    app = create_app(svc, api_config=api_cfg, manage_service_lifecycle=True)
    return TestClient(app)


def test_auth_me_returns_server_derived_role_and_capabilities(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        r_unauth = client.get("/api/v1/auth/me")
        assert r_unauth.status_code == 401

        r_reader = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {_READER}"})
        assert r_reader.status_code == 200
        body = r_reader.json()
        assert body["actor_id"] == "alice-reader"
        assert body["role"] == "reader"
        assert "inspect" in body["capabilities"]
        assert "submit_run" not in body["capabilities"]
        assert "decide_approval" not in body["capabilities"]
        assert _READER not in r_reader.text

        r_exec = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {_EXECUTOR}"})
        assert r_exec.status_code == 200
        assert "submit_run" in r_exec.json()["capabilities"]
        assert "decide_approval" not in r_exec.json()["capabilities"]

        r_op = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {_OPERATOR}"})
        assert r_op.status_code == 200
        assert "decide_approval" in r_op.json()["capabilities"]


def test_submit_resume_workflow_version_id_and_approvals_status_filter(tmp_path: Path) -> None:
    wf = WorkflowDefinition(
        name="gated_wf",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="gated",
                type=StepType.FUNCTION,
                function="action.sensitive",
                inputs={"msg": "hi"},
                outputs=("done",),
            ),
        ),
    )
    with _make_client(tmp_path) as client:
        reg = client.post(
            "/api/v1/workflows",
            headers={"Authorization": f"Bearer {_OPERATOR}"},
            json={"definition": wf.model_dump(mode="json")},
        )
        assert reg.status_code == 201
        wfv_id = reg.json()["workflow_version_id"]

        # Reader cannot submit
        r_forbid = client.post(
            "/api/v1/runs",
            headers={"Authorization": f"Bearer {_READER}"},
            json={"workflow_version_id": wfv_id, "inputs": {}, "execute_now": False},
        )
        assert r_forbid.status_code == 403

        # Executor submits pending run (202 Accepted) with idempotency key
        r_sub1 = client.post(
            "/api/v1/runs",
            headers={"Authorization": f"Bearer {_EXECUTOR}"},
            json={
                "workflow_version_id": wfv_id,
                "inputs": {},
                "idempotency_key": "idem-1",
                "execute_now": False,
            },
        )
        assert r_sub1.status_code == 202
        run_id = r_sub1.json()["run_id"]
        assert r_sub1.json()["status"] == "pending"

        # Duplicate idempotent submission deduplicates cleanly
        r_sub2 = client.post(
            "/api/v1/runs",
            headers={"Authorization": f"Bearer {_EXECUTOR}"},
            json={
                "workflow_version_id": wfv_id,
                "inputs": {},
                "idempotency_key": "idem-1",
                "execute_now": False,
            },
        )
        assert r_sub2.status_code == 202
        assert r_sub2.json()["run_id"] == run_id
        assert r_sub2.json()["deduplicated"] is True

        # Stage 14B regression: GET /runs/{run_id} includes exact workflow_version_id
        r_detail = client.get(
            f"/api/v1/runs/{run_id}",
            headers={"Authorization": f"Bearer {_READER}"},
        )
        assert r_detail.status_code == 200
        assert r_detail.json()["workflow_version_id"] == wfv_id

        # Stage 14C bug fix: POST /runs/{run_id}/resume returns exact workflow_version_id
        r_res = client.post(
            f"/api/v1/runs/{run_id}/resume",
            headers={"Authorization": f"Bearer {_EXECUTOR}"},
        )
        assert r_res.status_code == 200
        assert r_res.json()["workflow_version_id"] == wfv_id
        assert r_res.json()["status"] == "waiting_approval"

        # Approval appears in pending list
        r_pending = client.get(
            "/api/v1/approvals?status=requested",
            headers={"Authorization": f"Bearer {_READER}"},
        )
        assert r_pending.status_code == 200
        assert len(r_pending.json()) == 1
        app_id = r_pending.json()[0]["approval_id"]
        assert r_pending.json()[0]["step_id"] == "gated"

        # Executor cannot decide approval (403)
        r_exec_dec = client.post(
            f"/api/v1/approvals/{app_id}/decision",
            headers={"Authorization": f"Bearer {_EXECUTOR}"},
            json={"decision": "approve"},
        )
        assert r_exec_dec.status_code == 403

        # Operator decides approval; actor identity derived strictly from server credential
        r_op_dec = client.post(
            f"/api/v1/approvals/{app_id}/decision",
            headers={"Authorization": f"Bearer {_OPERATOR}"},
            json={"decision": "approve", "note": "Reviewed safe fixture."},
        )
        assert r_op_dec.status_code == 200
        assert r_op_dec.json()["status"] == "approved"
        assert r_op_dec.json()["decided_by"] == "carol-operator"

        # Pending list is now empty; status=all includes approved historical record
        r_empty = client.get(
            "/api/v1/approvals?status=requested",
            headers={"Authorization": f"Bearer {_READER}"},
        )
        assert r_empty.json() == []
        r_all = client.get(
            "/api/v1/approvals?status=all",
            headers={"Authorization": f"Bearer {_READER}"},
        )
        assert len(r_all.json()) == 1
        assert r_all.json()[0]["status"] == "approved"

        # Replay verification is strictly side-effect-free for reader
        r_rep = client.post(
            f"/api/v1/runs/{run_id}/replay",
            headers={"Authorization": f"Bearer {_READER}"},
            json={"mode": "full_structured"},
        )
        assert r_rep.status_code == 200
        assert r_rep.json()["live_model_calls"] == 0
        assert r_rep.json()["live_tool_calls"] == 0
        assert r_rep.json()["mcp_connections"] == 0
