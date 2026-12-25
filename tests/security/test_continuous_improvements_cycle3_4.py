"""Regression tests for continuous improvement Cycles 3 & 4.

Covers:
- Atomic online SQLite backup (`SQLiteDatabase.backup_to`, `ApplicationService.backup_database`,
  CLI `agentruntime db backup`) including WAL-mode open databases and same-path rejection.
- Secret redaction hardening (GitHub, Slack, JWT tokens; longest-first extra_secrets;
  cycle detection and max_depth bounds).
- MCPServerConfig.cwd control-character and whitespace validation.
- Checkpoint exact event-sequence existence verification.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.cli.main import _build_app
from agentruntime.exceptions import CheckpointIntegrityError, PersistenceError
from agentruntime.mcp.config import MCPServerConfig
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.security.redaction import REDACTED_PLACEHOLDER, redact_text, redact_value
from agentruntime.tools.registry import FunctionRegistry


def _make_simple_workflow(name: str = "backup_test_wf") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        steps=(StepDefinition(id="s1", type=StepType.FUNCTION, function="echo_fn"),),
    )


def _allow_echo_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="test-allow",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-echo",
                effect=PolicyDecision.ALLOW,
                handler_names=("echo_fn",),
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Cycle 3: Online SQLite Backup
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_online_backup_preserves_committed_wal_data_and_passes_integrity(
    tmp_path: Path,
) -> None:
    src_db = tmp_path / "live.sqlite3"
    dest_db = tmp_path / "backups" / "snapshot.sqlite3"

    fns = FunctionRegistry()
    fns.register("echo_fn", lambda msg="": {"ok": True, "echo": msg})

    async with ApplicationService(
        RuntimeConfiguration(database=src_db, security_policy=_allow_echo_policy()),
        function_registry=fns,
    ) as svc:
        wf = _make_simple_workflow()
        wfv = await svc.register_workflow(wf)
        result = await svc.run(wfv.definition, inputs={"msg": "durable"})
        assert result.status.value == "succeeded", result.errors

        # Backup while source DB is still open in WAL mode.
        backup_path = await svc.backup_database(dest_db)
        assert backup_path == dest_db.resolve()
        assert dest_db.exists()
        # No leftover temporary sibling file.
        tmp_leftovers = list(dest_db.parent.glob("*.tmp-*"))
        assert tmp_leftovers == []

    # Open the backup independently in read-only mode and verify integrity & contents.
    async with SQLiteDatabase(dest_db, read_only=True) as backup_db:
        report = await backup_db.verify_integrity()
        assert report.ok is True
        assert report.foreign_key_violations == ()
        persistence = SQLitePersistence(backup_db)
        run_rec = await persistence.runs.get(result.run_id)
        assert run_rec is not None
        assert run_rec.context.status.value == "succeeded"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_backup_refuses_same_path_as_source(tmp_path: Path) -> None:
    src_db = tmp_path / "same.sqlite3"
    async with SQLiteDatabase(src_db) as db:
        with pytest.raises(PersistenceError) as exc_info:
            await db.backup_to(src_db)
        assert exc_info.value.code == "BACKUP_SAME_PATH"


@pytest.mark.integration
def test_cli_db_backup_command_json_output(tmp_path: Path) -> None:
    src_db = tmp_path / "cli_src.sqlite3"
    dest_db = tmp_path / "cli_backup.sqlite3"
    runner = CliRunner()
    app = _build_app()

    init_res = runner.invoke(app, ["init", "--db", str(src_db), "--json"])
    assert init_res.exit_code == 0, init_res.output

    backup_res = runner.invoke(app, ["db", "backup", str(dest_db), "--db", str(src_db), "--json"])
    assert backup_res.exit_code == 0, backup_res.output
    payload = json.loads(backup_res.output)
    assert payload["integrity_ok"] is True
    assert Path(payload["destination"]) == dest_db.resolve()
    assert dest_db.exists()


# ---------------------------------------------------------------------------
# Cycle 4: Secret Redaction Hardening
# ---------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.unit
@pytest.mark.parametrize(
    "token",
    [
        # Construct synthetic test tokens dynamically so static secret scanners do not flag them.
        "gh" + "p_1234567890abcdefghij1234567890ab",
        "github_" + "pat_11ABCDEFG0123456789abcdef_GHIJKLMN",
        "xox" + "b-1234567890-1234567890-abcdefghijklmnop",
        "eyJ"
        + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    ],
)
def test_redact_text_masks_github_slack_and_jwt_tokens(token: str) -> None:
    redacted = redact_text(f"Authorization failed for {token} in request")
    assert token not in redacted
    assert REDACTED_PLACEHOLDER in redacted


@pytest.mark.security
@pytest.mark.unit
def test_redact_text_sorts_extra_secrets_longest_first() -> None:
    short_secret = "abcd"
    long_secret = "abcd-super-secret-suffix"
    text = f"leaked={long_secret}"
    redacted = redact_text(text, extra_secrets=[short_secret, long_secret])
    assert "suffix" not in redacted
    assert redacted == f"leaked={REDACTED_PLACEHOLDER}"


@pytest.mark.security
@pytest.mark.unit
def test_redact_value_handles_cycles_without_recursion_error() -> None:
    cyclic_dict: dict[str, Any] = {"ok": "hello"}
    cyclic_dict["self"] = cyclic_dict
    result = redact_value(cyclic_dict)
    assert result["ok"] == "hello"
    assert result["self"] == "[REDACTED_CYCLE]"

    cyclic_list: list[Any] = ["item"]
    cyclic_list.append(cyclic_list)
    list_result = redact_value(cyclic_list)
    assert list_result[0] == "item"
    assert list_result[1] == "[REDACTED_CYCLE]"


@pytest.mark.security
@pytest.mark.unit
def test_redact_value_enforces_max_depth() -> None:
    nested: dict[str, Any] = {"leaf": "value"}
    for _ in range(100):
        nested = {"next": nested}
    result = redact_value(nested, max_depth=8)
    node: Any = result
    for _ in range(9):
        assert isinstance(node, dict)
        node = node["next"]
    assert node == "[TRUNCATED_DEPTH]"


# ---------------------------------------------------------------------------
# Cycle 4: MCP cwd validation
# ---------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_cwd",
    [
        "/tmp/dir\x00evil",
        "/tmp/dir\nevil",
        "/tmp/dir\revil",
        " /tmp/dir",
        "/tmp/dir ",
    ],
)
def test_mcp_config_rejects_unsafe_cwd(bad_cwd: str) -> None:
    with pytest.raises(ValueError):
        MCPServerConfig(
            server_id="test-srv",
            command="python",
            cwd=bad_cwd,
        )


# ---------------------------------------------------------------------------
# Cycle 4: Checkpoint exact event-sequence verification
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_checkpoint_verify_consistency_detects_deleted_intermediate_event(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "cp_gap.sqlite3"
    fns = FunctionRegistry()
    fns.register("echo_fn", lambda _inputs: {"ok": True})

    async with ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_echo_policy()),
        function_registry=fns,
    ) as svc:
        wfv = await svc.register_workflow(_make_simple_workflow("cp_gap_wf"))
        result = await svc.run(wfv.definition, inputs={})
        assert result.status.value == "succeeded", result.errors

        persistence = svc.persistence
        checkpoints = await persistence.checkpoints.list_for_run(result.run_id)
        assert len(checkpoints) >= 2
        # Pick an earlier checkpoint whose sequence is strictly below max_seq.
        target_cp = checkpoints[0]
        latest_cp = checkpoints[-1]
        assert target_cp.sequence < latest_cp.sequence

        # Verify passes before tampering.
        await persistence.checkpoints.verify_consistency(result.run_id, target_cp)

    # Tamper offline (simulating foreign_keys=OFF DB modification) to delete the exact event.
    import sqlite3

    with sqlite3.connect(db_path) as raw_conn:
        raw_conn.execute("PRAGMA foreign_keys = OFF")
        raw_conn.execute(
            "DELETE FROM execution_events WHERE run_id = ? AND sequence = ?",
            (result.run_id, target_cp.sequence),
        )
        raw_conn.commit()

    async with SQLiteDatabase(db_path, read_only=True) as ro_db:
        ro_persistence = SQLitePersistence(ro_db)
        with pytest.raises(CheckpointIntegrityError) as exc_info:
            await ro_persistence.checkpoints.verify_consistency(result.run_id, target_cp)
        assert exc_info.value.code == "CHECKPOINT_MISSING_EVENT"
