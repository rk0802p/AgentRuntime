"""Stage 8 MCP integration tests using the real local stdio fixture subprocess."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import mcp.types as mcp_types
import pytest

from agentruntime.core.engine import ExecutionEngine
from agentruntime.exceptions import DatabaseOwnershipError
from agentruntime.mcp import (
    MCPClient,
    MCPError,
    MCPServerConfig,
    MCPToolTrustConfig,
    build_restricted_env,
    create_management_server,
    namespaced_tool_name,
    normalize_call_tool_result,
    register_trusted_mcp_tool,
    validate_mcp_output,
    validate_mcp_schema,
    verify_tool_compatibility,
)
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.execution import RunStatus
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import (
    ExecutionBudget,
    StepDefinition,
    StepType,
    WorkflowDefinition,
)
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.migrations import MIGRATIONS, get_schema_version
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.providers.registry import ProviderRegistry
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import ToolRegistry

_REPO_ROOT = str(Path(__file__).resolve().parents[2])


def _fixture_config(
    *,
    server_id: str = "local_fixture",
    store_path: Path | None = None,
    allowed_tools: tuple[str, ...] = (),
    request_timeout_seconds: float = 10.0,
    max_discovered_tools: int = 64,
    extra_env: dict[str, str] | None = None,
) -> MCPServerConfig:
    env = dict(extra_env or {})
    if store_path is not None:
        env["MCP_FIXTURE_STORE"] = str(store_path)
    return MCPServerConfig(
        server_id=server_id,
        command=sys.executable,
        args=("-m", "examples.mcp_fixture_server"),
        cwd=_REPO_ROOT,
        allowed_tools=allowed_tools,
        extra_env=env,
        connect_timeout_seconds=10.0,
        request_timeout_seconds=request_timeout_seconds,
        shutdown_timeout_seconds=5.0,
        max_discovered_tools=max_discovered_tools,
    )


def _load_fixture_store(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"idempotent_writes": {}, "approvals": [], "transient_attempts": {}}
    return dict(json.loads(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# 1. Config, namespacing, env restriction, schema & result normalization
# ---------------------------------------------------------------------------


def test_mcp_config_and_namespacing_validation() -> None:
    assert namespaced_tool_name("local_repo", "read_sample") == "mcp.local_repo.read_sample"
    with pytest.raises(ValueError):
        namespaced_tool_name("bad server!", "echo")
    with pytest.raises(ValueError):
        MCPServerConfig(server_id="s1", command="python\nrm -rf /")
    with pytest.raises(ValueError):
        MCPServerConfig(server_id="s1", command=sys.executable, args=("a\x00b",))


def test_restricted_env_excludes_unrelated_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-secret-do-not-leak")
    cfg = _fixture_config(extra_env={"SAFE_FLAG": "1"})
    env = build_restricted_env(cfg, inherited_defaults=("PATH", "SYSTEMROOT", "TEMP"))
    assert "OPENAI_API_KEY" not in env
    assert "GEMINI_API_KEY" not in env
    assert env["SAFE_FLAG"] == "1"


def test_mcp_schema_validation_rejects_remote_refs_and_bad_output() -> None:
    with pytest.raises(MCPError) as ref_exc:
        validate_mcp_schema(
            {"type": "object", "properties": {"a": {"$ref": "https://evil.example/s.json"}}},
            tool_name="mcp.s1.bad",
        )
    assert ref_exc.value.code == "REMOTE_SCHEMA_REF_BLOCKED"

    with pytest.raises(MCPError) as out_exc:
        validate_mcp_output(
            {"count": "not-int"},
            {"type": "object", "required": ["count"], "properties": {"count": {"type": "integer"}}},
            tool_name="mcp.s1.inv",
            max_result_bytes=4096,
        )
    assert out_exc.value.code == "INVALID_OUTPUT_SCHEMA"


def test_result_normalization_rejects_unsupported_content_and_errors() -> None:
    img_result = mcp_types.CallToolResult(
        content=[mcp_types.ImageContent(type="image", data="AAAA", mimeType="image/png")],
        is_error=False,
    )
    with pytest.raises(MCPError) as img_exc:
        normalize_call_tool_result(
            img_result,
            tool_name="mcp.s1.img",
            server_id="s1",
            max_result_bytes=4096,
        )
    assert img_exc.value.code == "UNSUPPORTED_MCP_CONTENT"

    err_result = mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text="boom")],
        is_error=True,
    )
    with pytest.raises(MCPError) as err_exc:
        normalize_call_tool_result(
            err_result,
            tool_name="mcp.s1.err",
            server_id="s1",
            max_result_bytes=4096,
        )
    assert err_exc.value.code == "MCP_TOOL_EXECUTION_ERROR"


# ---------------------------------------------------------------------------
# 2. Real stdio subprocess discovery, invocation, limits, timeout, drift
# ---------------------------------------------------------------------------


async def test_real_stdio_discovery_invocation_and_shutdown(tmp_path: Path) -> None:
    cfg = _fixture_config(
        store_path=tmp_path / "store.json",
        allowed_tools=("echo", "read_sample", "compute_statistics"),
    )
    async with MCPClient(cfg) as client:
        health = client.health()
        assert health.connected is True
        assert health.protocol_version is not None

        discovery = await client.discover_tools()
        names = {t.remote_name for t in discovery.tools}
        assert {"echo", "read_sample", "compute_statistics"}.issubset(names)
        assert discovery.rejected == ()

        echo_tool = client.get_discovered_tool("echo")
        assert echo_tool is not None
        res = await client.call_tool(
            remote_name="echo",
            arguments={"message": "hello-mcp"},
            input_schema=echo_tool.input_schema,
            output_schema=echo_tool.output_schema,
        )
        assert res["echo"] == "hello-mcp"
        assert res["length"] == 9

        # Invalid arguments rejected BEFORE protocol dispatch.
        with pytest.raises(MCPError) as inv_exc:
            await client.call_tool(
                remote_name="echo",
                arguments={"wrong_field": 123},
                input_schema=echo_tool.input_schema,
            )
        assert inv_exc.value.code == "INVALID_INPUT_SCHEMA"

    assert client.is_connected is False


async def test_discovery_limit_and_disabled_server() -> None:
    disabled_cfg = MCPServerConfig(
        server_id="disabled",
        command=sys.executable,
        args=("-m", "examples.mcp_fixture_server"),
        enabled=False,
    )
    client_disabled = MCPClient(disabled_cfg)
    with pytest.raises(MCPError) as dis_exc:
        await client_disabled.connect()
    assert dis_exc.value.code == "MCP_SERVER_DISABLED"

    limited_cfg = _fixture_config(max_discovered_tools=2)
    async with MCPClient(limited_cfg) as client:
        with pytest.raises(MCPError) as lim_exc:
            await client.discover_tools()
        assert lim_exc.value.code == "MCP_DISCOVERY_LIMIT_EXCEEDED"


async def test_mcp_request_timeout_and_schema_drift_detection() -> None:
    cfg = _fixture_config(request_timeout_seconds=0.3)
    async with MCPClient(cfg) as client:
        discovery = await client.discover_tools()
        slow = next(t for t in discovery.tools if t.remote_name == "slow_operation")
        with pytest.raises(MCPError) as to_exc:
            await client.call_tool(
                remote_name="slow_operation",
                arguments={"delay_seconds": 3.0},
                input_schema=slow.input_schema,
            )
        assert to_exc.value.code == "MCP_REQUEST_TIMEOUT"
        assert to_exc.value.outcome_ambiguous is True

        # Fingerprint change fails closed.
        with pytest.raises(MCPError) as drift_exc:
            verify_tool_compatibility(
                expected_fingerprint="different-fp",
                expected_server_fingerprint=slow.server_config_fingerprint,
                current_tool=slow,
                current_config=cfg,
            )
        assert drift_exc.value.code == "MCP_TOOL_SCHEMA_CHANGED"

        # Server config change fails closed.
        other_cfg = _fixture_config(server_id="local_fixture", request_timeout_seconds=5.0)
        other_cfg = other_cfg.model_copy(update={"args": ("-m", "other_module")})
        with pytest.raises(MCPError) as cfg_exc:
            verify_tool_compatibility(
                expected_fingerprint=slow.definition_fingerprint,
                expected_server_fingerprint=slow.server_config_fingerprint,
                current_tool=slow,
                current_config=other_cfg,
            )
        assert cfg_exc.value.code == "MCP_SERVER_CONFIG_CHANGED"


async def test_namespacing_prevents_collisions_across_two_servers(tmp_path: Path) -> None:
    cfg_a = _fixture_config(server_id="server_a", store_path=tmp_path / "a.json")
    cfg_b = _fixture_config(server_id="server_b", store_path=tmp_path / "b.json")
    tools = ToolRegistry()
    async with MCPClient(cfg_a) as client_a, MCPClient(cfg_b) as client_b:
        disc_a = await client_a.discover_tools()
        disc_b = await client_b.discover_tools()
        echo_a = next(t for t in disc_a.tools if t.remote_name == "echo")
        echo_b = next(t for t in disc_b.tools if t.remote_name == "echo")
        register_trusted_mcp_tool(
            tools,
            client=client_a,
            discovered=echo_a,
            trust_config=MCPToolTrustConfig(
                server_id="server_a",
                remote_name="echo",
                side_effect=SideEffectCategory.PURE,
            ),
        )
        register_trusted_mcp_tool(
            tools,
            client=client_b,
            discovered=echo_b,
            trust_config=MCPToolTrustConfig(
                server_id="server_b",
                remote_name="echo",
                side_effect=SideEffectCategory.PURE,
            ),
        )
        assert "mcp.server_a.echo" in tools.names()
        assert "mcp.server_b.echo" in tools.names()


# ---------------------------------------------------------------------------
# 3. Security, approval, idempotency, and agent integration through shared engine
# ---------------------------------------------------------------------------


async def test_unauthorized_mcp_tool_denied_and_never_dispatched(tmp_path: Path) -> None:
    cfg = _fixture_config(
        store_path=tmp_path / "sec.json",
        allowed_tools=("read_sample", "restricted_operation"),
    )
    tools = ToolRegistry()
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        restricted = next(t for t in disc.tools if t.remote_name == "restricted_operation")
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=restricted,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="restricted_operation",
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            ),
        )
        deny_policy = SecurityPolicy(
            policy_id="deny-restricted",
            version="1.0.0",
            rules=(
                PolicyRule(
                    id="deny-mcp-restricted",
                    effect=PolicyDecision.DENY,
                    handler_names=("mcp.local_fixture.restricted_operation",),
                ),
            ),
        )
        async with SQLiteDatabase(tmp_path / "sec.db") as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=SQLitePersistence(db),
                security_policy=deny_policy,
            )
            wf = WorkflowDefinition(
                name="deny-mcp-wf",
                version="1.0.0",
                steps=(
                    StepDefinition(
                        id="s1",
                        type=StepType.TOOL,
                        tool="mcp.local_fixture.restricted_operation",
                        inputs={"action": "delete_all"},
                    ),
                ),
            )
            res = await engine.run(wf)
            assert res.status is RunStatus.FAILED
            assert next(e for e in res.errors if e.step_id == "s1").code == "POLICY_DENIED"
            audits = await engine.list_audit_records(res.run_id)
            assert len(audits) == 1
            assert audits[0].decision == "deny"


async def test_mcp_approval_survives_restart_and_runs_only_after_approval(tmp_path: Path) -> None:
    store_path = tmp_path / "approval_store.json"
    db_path = tmp_path / "approval.db"
    cfg = _fixture_config(store_path=store_path, allowed_tools=("approval_required_write",))
    policy = SecurityPolicy(
        policy_id="mcp-approval-pol",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="approve-mcp-write",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("mcp.local_fixture.approval_required_write",),
            ),
        ),
    )
    wf = WorkflowDefinition(
        name="mcp-approval-wf",
        version="1.0.0",
        steps=(
            StepDefinition(
                id="s1",
                type=StepType.TOOL,
                tool="mcp.local_fixture.approval_required_write",
                inputs={"target": "report.txt", "content": "approved-via-mcp"},
            ),
        ),
    )

    # Phase 1: run until WAITING_APPROVAL and shut down MCP client + DB.
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        write_tool = next(t for t in disc.tools if t.remote_name == "approval_required_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=write_tool,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="approval_required_write",
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            paused = await engine.run(wf)
            assert paused.status is RunStatus.WAITING_APPROVAL
            assert _load_fixture_store(store_path)["approvals"] == []

    # Phase 2: fresh MCP client & DB connection approve and resume.
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        write_tool = next(t for t in disc.tools if t.remote_name == "approval_required_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=write_tool,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="approval_required_write",
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            pending = await engine.list_pending_approvals(run_id=paused.run_id)
            assert len(pending) == 1
            assert pending[0].request.status is ApprovalStatus.REQUESTED
            await engine.approve_request(pending[0].request.approval_id, decided_by="operator-1")
            resumed = await engine.resume(paused.run_id)
            assert resumed.status is RunStatus.SUCCEEDED
            assert len(_load_fixture_store(store_path)["approvals"]) == 1


async def test_mcp_cooperative_idempotent_write_deduplicates(tmp_path: Path) -> None:
    store_path = tmp_path / "idem_store.json"
    cfg = _fixture_config(store_path=store_path, allowed_tools=("idempotent_write",))
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        idem = next(t for t in disc.tools if t.remote_name == "idempotent_write")
        tools = ToolRegistry()
        entry = register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=idem,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="idempotent_write",
                side_effect=SideEffectCategory.IDEMPOTENT,
                supports_idempotency_key=True,
            ),
        )
        first = await entry.handler(
            {"idempotency_key": "op-123", "target": "doc", "value": "hello"}
        )
        second = await entry.handler(
            {"idempotency_key": "op-123", "target": "doc", "value": "hello"}
        )
        assert first["deduplicated"] is False
        assert second["deduplicated"] is True
        assert first["effect_index"] == second["effect_index"] == 1
        assert len(_load_fixture_store(store_path)["idempotent_writes"]) == 1


async def test_agent_invokes_real_mcp_tool_through_shared_dispatcher(tmp_path: Path) -> None:
    cfg = _fixture_config(
        store_path=tmp_path / "agent_mcp.json",
        allowed_tools=("read_sample", "compute_statistics"),
    )
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        tools = ToolRegistry()
        for remote_name in ("read_sample", "compute_statistics"):
            discovered = next(t for t in disc.tools if t.remote_name == remote_name)
            register_trusted_mcp_tool(
                tools,
                client=client,
                discovered=discovered,
                trust_config=MCPToolTrustConfig(
                    server_id=cfg.server_id,
                    remote_name=remote_name,
                    side_effect=SideEffectCategory.READ_ONLY,
                ),
            )
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    mock_tool_calls_response(
                        [("c1", "mcp.local_fixture.read_sample", {"sample_id": "s-42"})]
                    ),
                    mock_tool_calls_response(
                        [
                            (
                                "c2",
                                "mcp.local_fixture.compute_statistics",
                                {"values": [2.0, 4.0, 6.0]},
                            )
                        ]
                    ),
                    mock_final_response(structured_output={"sample_id": "s-42", "mean": 4.0}),
                ]
            ),
            default_model="mock-v1",
        )
        policy = SecurityPolicy(
            policy_id="allow-mcp-read",
            version="1.0.0",
            rules=(
                PolicyRule(
                    id="allow-local-fixture",
                    effect=PolicyDecision.ALLOW,
                    handler_names=(
                        "mcp.local_fixture.read_sample",
                        "mcp.local_fixture.compute_statistics",
                    ),
                ),
            ),
        )
        wf = WorkflowDefinition(
            name="agent-mcp-wf",
            version="1.0.0",
            budget=ExecutionBudget(max_model_calls=5, max_tool_calls=5, max_agent_iterations=5),
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=(
                        "mcp.local_fixture.read_sample",
                        "mcp.local_fixture.compute_statistics",
                    ),
                    inputs={"task": "Read sample s-42 and compute stats."},
                ),
            ),
        )
        async with SQLiteDatabase(tmp_path / "agent_mcp.db") as db:
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=SQLitePersistence(db),
                security_policy=policy,
            )
            res = await engine.run(wf)
            assert res.status is RunStatus.SUCCEEDED
            assert res.outputs["agent_1"] == {"sample_id": "s-42", "mean": 4.0}
            audits = await engine.list_audit_records(res.run_id)
            assert len(audits) == 2
            assert all(a.decision == "allow" for a in audits)


# ---------------------------------------------------------------------------
# 4. Runtime management MCP server & ownership enforcement
# ---------------------------------------------------------------------------


async def test_management_mcp_server_restricted_operations(tmp_path: Path) -> None:
    tools = ToolRegistry()
    tools.register("echo_local", lambda a: {"msg": a["msg"]}, side_effect=SideEffectCategory.PURE)
    wf_allowed = WorkflowDefinition(
        name="allowed_wf",
        version="1.0.0",
        steps=(
            StepDefinition(id="s1", type=StepType.TOOL, tool="echo_local", inputs={"msg": "hi"}),
        ),
    )
    wf_denied = WorkflowDefinition(
        name="restricted_wf",
        version="1.0.0",
        steps=(
            StepDefinition(id="s1", type=StepType.TOOL, tool="echo_local", inputs={"msg": "no"}),
        ),
    )
    policy = SecurityPolicy(
        policy_id="mgmt-allow",
        version="1.0.0",
        rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
    )
    async with SQLiteDatabase(tmp_path / "mgmt.db") as db:
        engine = ExecutionEngine(
            tool_registry=tools,
            persistence=SQLitePersistence(db),
            security_policy=policy,
        )
        server = create_management_server(
            engine=engine,
            workflows={wf_allowed.name: wf_allowed, wf_denied.name: wf_denied},
            startable_workflow_names=(wf_allowed.name,),
        )
        listed_tools = await server.list_tools()
        tool_names = {t.name for t in listed_tools}
        assert tool_names == {
            "list_workflows",
            "describe_workflow",
            "start_workflow",
            "get_run_status",
            "get_run_summary",
            "list_pending_approvals",
        }
        assert "approve_request" not in tool_names
        assert "reject_request" not in tool_names

        # Competing executor on the same DB fails fast with DatabaseOwnershipError.
        with pytest.raises(DatabaseOwnershipError):
            async with SQLiteDatabase(tmp_path / "mgmt.db"):
                pass

        # Start permitted workflow via management server tool.
        wf_list = await server.call_tool("list_workflows", {})
        assert len(wf_list.structured_content["workflows"]) == 2  # type: ignore[index]

        started = await server.call_tool("start_workflow", {"name": "allowed_wf"})
        run_id = started.structured_content["run_id"]  # type: ignore[index]
        assert started.structured_content["status"] == "succeeded"  # type: ignore[index]

        status = await server.call_tool("get_run_status", {"run_id": run_id})
        assert status.structured_content["status"] == "succeeded"  # type: ignore[index]

        denied = await server.call_tool("start_workflow", {"name": "restricted_wf"})
        assert denied.structured_content["code"] == "WORKFLOW_START_DENIED"  # type: ignore[index]


async def test_v005_to_v006_migration_preserves_integrity(tmp_path: Path) -> None:
    db_path = tmp_path / "v5_to_v6.db"
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:5]) as db:
        assert await get_schema_version(db.connection) == 5
    async with SQLiteDatabase(db_path, migrations=MIGRATIONS[:6]) as db:
        assert await get_schema_version(db.connection) == 6
        report = await db.verify_integrity()
        assert report.ok is True


def test_subprocess_crash_after_mcp_tool_result_reuses_persisted_result(tmp_path: Path) -> None:
    """Verify real subprocess crash recovery reuses persisted MCP result without re-call."""
    db_path = tmp_path / "mcp_crash.db"
    store_path = tmp_path / "mcp_crash_store.json"
    script = textwrap.dedent(
        f"""
        import asyncio, os, sys
        from pathlib import Path
        from agentruntime.core.engine import ExecutionEngine
        from agentruntime.mcp import (
            MCPClient,
            MCPServerConfig,
            MCPToolTrustConfig,
            register_trusted_mcp_tool,
        )
        from agentruntime.models.tool import SideEffectCategory
        from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
        from agentruntime.persistence.database import SQLiteDatabase
        from agentruntime.persistence.repositories import SQLitePersistence
        from agentruntime.providers.mock import (
            MockModelProvider,
            mock_final_response,
            mock_tool_calls_response,
        )
        from agentruntime.providers.registry import ProviderRegistry
        from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
        from agentruntime.tools.registry import ToolRegistry

        def hook(boundary):
            if boundary == "after_tool_result":
                os._exit(45)

        async def main():
            cfg = MCPServerConfig(
                server_id="local_fixture",
                command=sys.executable,
                args=("-m", "examples.mcp_fixture_server"),
                cwd={_REPO_ROOT!r},
                allowed_tools=("approval_required_write",),
                extra_env={{"MCP_FIXTURE_STORE": {str(store_path)!r}}},
            )
            async with MCPClient(cfg) as client:
                disc = await client.discover_tools()
                w = next(t for t in disc.tools if t.remote_name == "approval_required_write")
                tools = ToolRegistry()
                register_trusted_mcp_tool(
                    tools,
                    client=client,
                    discovered=w,
                    trust_config=MCPToolTrustConfig(
                        server_id=cfg.server_id,
                        remote_name="approval_required_write",
                        side_effect=SideEffectCategory.NON_IDEMPOTENT,
                    ),
                )
                providers = ProviderRegistry()
                providers.register(
                    "mock",
                    MockModelProvider([
                        mock_tool_calls_response([
                            (
                                "c1",
                                "mcp.local_fixture.approval_required_write",
                                {{"target": "a", "content": "b"}},
                            )
                        ]),
                        mock_final_response(content="mcp-recovered"),
                    ]),
                    default_model="mock-v1",
                )
                policy = SecurityPolicy(
                    policy_id="allow-p",
                    version="1.0.0",
                    rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
                )
                wf = WorkflowDefinition(
                    name="mcp-crash-wf",
                    version="1.0.0",
                    steps=(
                        StepDefinition(
                            id="agent_1",
                            type=StepType.AGENT,
                            provider="mock",
                            allowed_tools=("mcp.local_fixture.approval_required_write",),
                            inputs={{"task": "Write once via MCP."}},
                        ),
                    ),
                )
                async with SQLiteDatabase(Path({str(db_path)!r})) as db:
                    engine = ExecutionEngine(
                        tool_registry=tools,
                        provider_registry=providers,
                        persistence=SQLitePersistence(db),
                        security_policy=policy,
                        agent_fault_hook=hook,
                    )
                    await engine.run(wf)

        asyncio.run(main())
        """
    )
    proc = subprocess.run([sys.executable, "-c", script], check=False, env=dict(os.environ))
    assert proc.returncode == 45
    assert len(_load_fixture_store(store_path)["approvals"]) == 1

    async def _resume() -> None:
        cfg = _fixture_config(store_path=store_path, allowed_tools=("approval_required_write",))
        async with MCPClient(cfg) as client:
            disc = await client.discover_tools()
            w = next(t for t in disc.tools if t.remote_name == "approval_required_write")
            tools = ToolRegistry()
            register_trusted_mcp_tool(
                tools,
                client=client,
                discovered=w,
                trust_config=MCPToolTrustConfig(
                    server_id=cfg.server_id,
                    remote_name="approval_required_write",
                    side_effect=SideEffectCategory.NON_IDEMPOTENT,
                ),
            )
            mock = MockModelProvider(
                [
                    mock_tool_calls_response(
                        [
                            (
                                "c1",
                                "mcp.local_fixture.approval_required_write",
                                {"target": "a", "content": "b"},
                            )
                        ]
                    ),
                    mock_final_response(content="mcp-recovered"),
                ]
            )
            providers = ProviderRegistry()
            providers.register("mock", mock, default_model="mock-v1")
            policy = SecurityPolicy(
                policy_id="allow-p",
                version="1.0.0",
                rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
            )
            async with SQLiteDatabase(db_path) as db:
                engine = ExecutionEngine(
                    tool_registry=tools,
                    provider_registry=providers,
                    persistence=SQLitePersistence(db),
                    security_policy=policy,
                )
                interrupted = await engine.list_interrupted_runs()
                resumed = await engine.resume(interrupted[0])
                assert resumed.status is RunStatus.SUCCEEDED
                assert resumed.outputs["agent_1"] == {"content": "mcp-recovered"}
                assert len(_load_fixture_store(store_path)["approvals"]) == 1
                assert mock.call_count == 1

    import asyncio

    asyncio.run(_resume())


async def test_mcp_full_fingerprint_in_registered_version(tmp_path: Path) -> None:
    cfg = _fixture_config(store_path=tmp_path / "fp.json", allowed_tools=("echo",))
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        echo = next(t for t in disc.tools if t.remote_name == "echo")
        tools = ToolRegistry()
        entry = register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=echo,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="echo",
                side_effect=SideEffectCategory.PURE,
            ),
        )
        assert entry.version == f"1.0.0-{echo.definition_fingerprint}"
        assert len(echo.definition_fingerprint) == 64


async def test_runtime_mediated_mcp_idempotency_through_agent_and_ledger(tmp_path: Path) -> None:
    store_path = tmp_path / "agent_idem.json"
    db_path = tmp_path / "agent_idem.db"
    cfg = _fixture_config(store_path=store_path, allowed_tools=("idempotent_write",))
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        idem = next(t for t in disc.tools if t.remote_name == "idempotent_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=idem,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="idempotent_write",
                side_effect=SideEffectCategory.IDEMPOTENT,
                supports_idempotency_key=True,
                idempotency_param_name="idempotency_key",
            ),
        )
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    # Model intentionally omits idempotency_key; runtime must inject it.
                    mock_tool_calls_response(
                        [
                            (
                                "c1",
                                "mcp.local_fixture.idempotent_write",
                                {"target": "ledger-doc", "value": "v1"},
                            )
                        ]
                    ),
                    mock_final_response(content="idem-done"),
                ]
            ),
            default_model="mock-v1",
        )
        policy = SecurityPolicy(
            policy_id="allow-idem",
            version="1.0.0",
            rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
        )
        wf = WorkflowDefinition(
            name="agent-idem-wf",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("mcp.local_fixture.idempotent_write",),
                    inputs={"task": "Write idempotently."},
                ),
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            persistence = SQLitePersistence(db)
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=persistence,
                security_policy=policy,
            )
            res = await engine.run(wf)
            assert res.status is RunStatus.SUCCEEDED

            store = _load_fixture_store(store_path)
            writes = store["idempotent_writes"]
            assert len(writes) == 1
            op_key = next(iter(writes.keys()))
            ledger_entry = await persistence.get_operation_ledger(op_key)
            assert ledger_entry is not None
            assert ledger_entry.external_idempotency_key == op_key
            assert ledger_entry.dispatch_state == "succeeded"


async def test_crash_after_dispatched_non_idempotent_mcp_does_not_repeat(tmp_path: Path) -> None:
    store_path = tmp_path / "non_idem_crash.json"
    db_path = tmp_path / "non_idem_crash.db"
    cfg = _fixture_config(store_path=store_path, allowed_tools=("approval_required_write",))
    async with MCPClient(cfg) as client:
        disc = await client.discover_tools()
        write_tool = next(t for t in disc.tools if t.remote_name == "approval_required_write")
        tools = ToolRegistry()
        register_trusted_mcp_tool(
            tools,
            client=client,
            discovered=write_tool,
            trust_config=MCPToolTrustConfig(
                server_id=cfg.server_id,
                remote_name="approval_required_write",
                side_effect=SideEffectCategory.NON_IDEMPOTENT,
            ),
        )
        providers = ProviderRegistry()
        providers.register(
            "mock",
            MockModelProvider(
                [
                    mock_tool_calls_response(
                        [
                            (
                                "c1",
                                "mcp.local_fixture.approval_required_write",
                                {"target": "x", "content": "y"},
                            )
                        ]
                    ),
                    mock_final_response(content="should-see-unknown-outcome"),
                ]
            ),
            default_model="mock-v1",
        )
        policy = SecurityPolicy(
            policy_id="allow-p",
            version="1.0.0",
            rules=(PolicyRule(id="allow-all", effect=PolicyDecision.ALLOW),),
        )
        wf = WorkflowDefinition(
            name="non-idem-crash-wf",
            version="1.0.0",
            steps=(
                StepDefinition(
                    id="agent_1",
                    type=StepType.AGENT,
                    provider="mock",
                    allowed_tools=("mcp.local_fixture.approval_required_write",),
                    inputs={"task": "Write once."},
                ),
            ),
        )
        async with SQLiteDatabase(db_path) as db:
            persistence = SQLitePersistence(db)
            engine = ExecutionEngine(
                tool_registry=tools,
                provider_registry=providers,
                persistence=persistence,
                security_policy=policy,
            )

            # Seed an interrupted run where the model requested the tool and
            # operation_ledger already recorded 'dispatched' before crashing.
            paused_or_run = await engine.run(wf)
            assert paused_or_run.status is RunStatus.SUCCEEDED
            assert len(_load_fixture_store(store_path)["approvals"]) == 1

            # Verify ledger entry blocks blind re-dispatch if reset to dispatched.
            cur = await db.connection.execute(
                "SELECT logical_operation_id FROM operation_ledger LIMIT 1"
            )
            row = await cur.fetchone()
            await cur.close()
            assert row is not None
            op_id = str(row[0])
            async with db.transaction() as conn:
                await conn.execute(
                    "UPDATE operation_ledger SET dispatch_state = 'dispatched' "
                    "WHERE logical_operation_id = ?",
                    (op_id,),
                )
                await conn.execute(
                    "UPDATE agent_tool_requests SET status = 'pending' "
                    "WHERE logical_operation_id = ?",
                    (op_id,),
                )
                await conn.execute(
                    "UPDATE runs SET status = 'running' WHERE run_id = ?",
                    (paused_or_run.run_id,),
                )
                await conn.execute(
                    "UPDATE step_runs SET status = 'running' WHERE run_id = ?",
                    (paused_or_run.run_id,),
                )
                await conn.execute(
                    "UPDATE agent_sessions SET status = 'running' WHERE run_id = ?",
                    (paused_or_run.run_id,),
                )
            resumed = await engine.resume(paused_or_run.run_id)
            assert resumed.status is RunStatus.SUCCEEDED
            # Still only 1 external effect — the non-idempotent MCP tool was NOT repeated!
            assert len(_load_fixture_store(store_path)["approvals"]) == 1
            ledger_after = await persistence.get_operation_ledger(op_id)
            assert ledger_after is not None
            assert ledger_after.dispatch_state == "outcome_unknown"
