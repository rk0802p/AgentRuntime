"""Regression tests for continuous improvement Cycle 5 (IMP-014..IMP-016).

Covers:
- PolicyEvaluator recursive/expanded `allowed_roots` path validation.
- ApiTokenCredential `enabled` and `expires_at` lifecycle & zero-downtime rotation.
- SQLiteDatabase.restore_from atomic verified restore (including live-lock & overwrite guards).
- SQLiteDatabase.prune_terminal_runs FK-safe retention pruning (dry-run and apply).
- CLI `agentruntime db restore` and `agentruntime db prune`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentruntime.api.auth import ApiAuthError, authenticate_request
from agentruntime.application.configuration import (
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import ApplicationService
from agentruntime.cli.main import _build_app
from agentruntime.exceptions import DatabaseOwnershipError, PersistenceError
from agentruntime.models.common import sha256_hex
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.security.evaluator import AuthorizationRequest, PolicyEvaluator
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry


def _make_workflow(name: str = "cycle5_wf") -> WorkflowDefinition:
    return WorkflowDefinition(
        name=name,
        version="1.0.0",
        steps=(StepDefinition(id="s1", type=StepType.FUNCTION, function="echo_fn"),),
    )


def _allow_echo_policy() -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="cycle5-allow",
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
# IMP-014: PolicyEvaluator recursive & expanded allowed_roots
# ---------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.unit
@pytest.mark.parametrize(
    "arguments",
    [
        {"config": {"output_path": "../escape.txt"}},
        {"src": "../outside.txt"},
        {"source_path": "../outside.txt"},
        {"filename": "../escape.txt"},
        {"dir": "../escape_dir"},
        {"input_path": "../secret.txt"},
        {"nested": [{"target": ["ok.txt", "../../etc/passwd"]}]},
    ],
)
def test_evaluator_allowed_roots_blocks_nested_and_expanded_path_keys(
    tmp_path: Path,
    arguments: dict[str, object],
) -> None:
    root = tmp_path / "sandbox"
    root.mkdir()
    policy = SecurityPolicy(
        policy_id="fs-policy",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-fs-in-root",
                effect=PolicyDecision.ALLOW,
                handler_names=("write_file",),
                allowed_roots=(str(root),),
            ),
        ),
    )
    evaluator = PolicyEvaluator(policy)
    req = AuthorizationRequest(
        workflow_name="wf",
        step_id="s1",
        step_type=StepType.TOOL,
        handler_name="write_file",
        handler_version="1.0.0",
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
        arguments=arguments,
        argument_hash=sha256_hex(arguments),
    )
    result = evaluator.evaluate(req)
    assert result.decision is PolicyDecision.DENY


@pytest.mark.security
@pytest.mark.unit
def test_evaluator_allowed_roots_allows_safe_nested_path(tmp_path: Path) -> None:
    root = tmp_path / "sandbox"
    root.mkdir()
    safe_file = str(root / "notes.txt")
    policy = SecurityPolicy(
        policy_id="fs-policy",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-fs-in-root",
                effect=PolicyDecision.ALLOW,
                handler_names=("write_file",),
                allowed_roots=(str(root),),
            ),
        ),
    )
    evaluator = PolicyEvaluator(policy)
    args = {"config": {"output_path": safe_file}}
    req = AuthorizationRequest(
        workflow_name="wf",
        step_id="s1",
        step_type=StepType.TOOL,
        handler_name="write_file",
        handler_version="1.0.0",
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
        arguments=args,
        argument_hash=sha256_hex(args),
    )
    assert evaluator.evaluate(req).decision is PolicyDecision.ALLOW


# ---------------------------------------------------------------------------
# IMP-015: Token lifecycle & rotation
# ---------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.unit
def test_api_token_disabled_expired_and_rotation() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    disabled = ApiTokenCredential(
        token="disabled-token-0123456789",
        role=ApiRole.READER,
        actor_id="old-disabled",
        enabled=False,
    )
    expired = ApiTokenCredential(
        token="expired-token-0123456789",
        role=ApiRole.READER,
        actor_id="old-expired",
        expires_at=now - timedelta(minutes=1),
    )
    active = ApiTokenCredential(
        token="active-new-token-0123456789",
        role=ApiRole.OPERATOR,
        actor_id="new-active",
        expires_at=now + timedelta(hours=1),
    )
    assert "active-new-token" not in repr(active)

    creds = (disabled, expired, active)
    with pytest.raises(ApiAuthError) as exc_disabled:
        authenticate_request(
            authorization_header=f"Bearer {disabled.token}",
            query_params=(),
            credentials=creds,
            now=now,
        )
    assert exc_disabled.value.code == "TOKEN_DISABLED"
    assert exc_disabled.value.status_code == 401

    with pytest.raises(ApiAuthError) as exc_expired:
        authenticate_request(
            authorization_header=f"Bearer {expired.token}",
            query_params=(),
            credentials=creds,
            now=now,
        )
    assert exc_expired.value.code == "TOKEN_EXPIRED"
    assert exc_expired.value.status_code == 401

    principal = authenticate_request(
        authorization_header=f"Bearer {active.token}",
        query_params=(),
        credentials=creds,
        now=now,
    )
    assert principal.actor_id == "new-active"
    assert principal.role is ApiRole.OPERATOR


@pytest.mark.unit
def test_api_token_rejects_naive_expires_at() -> None:
    with pytest.raises(ValueError):
        ApiTokenCredential(
            token="naive-expiry-token-0123456789",
            role=ApiRole.READER,
            actor_id="bad",
            expires_at=datetime(2026, 6, 1, 12, 0),
        )


# ---------------------------------------------------------------------------
# IMP-016: SQLite restore & retention pruning
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_restore_from_verified_backup_and_guards(tmp_path: Path) -> None:
    src_db = tmp_path / "src.sqlite3"
    backup_db = tmp_path / "backup.sqlite3"
    restored_db = tmp_path / "restored.sqlite3"

    fns = FunctionRegistry()
    fns.register("echo_fn", lambda _inputs: {"ok": True})

    async with ApplicationService(
        RuntimeConfiguration(database=src_db, security_policy=_allow_echo_policy()),
        function_registry=fns,
    ) as svc:
        wfv = await svc.register_workflow(_make_workflow("restore_wf"))
        run_res = await svc.run(wfv.definition, inputs={})
        assert run_res.status.value == "succeeded"
        await svc.backup_database(backup_db)

    # Restore into fresh path succeeds.
    out = await SQLiteDatabase.restore_from(backup_db, restored_db)
    assert out == restored_db.resolve()

    async with SQLiteDatabase(restored_db, read_only=True) as check_db:
        assert (await check_db.verify_integrity()).ok is True
        rec = await SQLitePersistence(check_db).runs.get(run_res.run_id)
        assert rec is not None
        assert rec.context.status.value == "succeeded"

    # Refuses overwrite without force=True.
    with pytest.raises(PersistenceError) as exc_exists:
        await SQLiteDatabase.restore_from(backup_db, restored_db)
    assert exc_exists.value.code == "RESTORE_TARGET_EXISTS"

    # Succeeds with force=True when unlocked.
    await SQLiteDatabase.restore_from(backup_db, restored_db, force=True)

    # Refuses to overwrite a database owned by an active executor lock.
    async with SQLiteDatabase(restored_db):
        with pytest.raises(DatabaseOwnershipError):
            await SQLiteDatabase.restore_from(backup_db, restored_db, force=True)

    # Rejects corrupt backup file.
    corrupt_path = tmp_path / "corrupt.sqlite3"
    corrupt_path.write_bytes(b"not a valid sqlite database file")
    with pytest.raises(PersistenceError):
        await SQLiteDatabase.restore_from(corrupt_path, tmp_path / "should_not_exist.sqlite3")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_prune_terminal_runs_respects_dry_run_status_and_foreign_keys(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "prune.sqlite3"
    fns = FunctionRegistry()
    fns.register("echo_fn", lambda _inputs: {"ok": True})

    async with ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=_allow_echo_policy()),
        function_registry=fns,
    ) as svc:
        wfv = await svc.register_workflow(_make_workflow("prune_wf"))
        old_run = await svc.run(wfv.definition, inputs={})
        recent_run = await svc.run(wfv.definition, inputs={})
        pending_accepted = await svc.submit_run(wfv.definition, inputs={})

        # Age old_run and pending_accepted to 60 days ago; keep recent_run fresh.
        old_ts = (datetime.now(UTC) - timedelta(days=60)).isoformat()
        async with svc.persistence.db.transaction() as conn:
            await conn.execute(
                "UPDATE runs SET created_at = ?, finished_at = ?, updated_at = ? WHERE run_id = ?",
                (old_ts, old_ts, old_ts, old_run.run_id),
            )
            await conn.execute(
                "UPDATE runs SET created_at = ?, updated_at = ? WHERE run_id = ?",
                (old_ts, old_ts, pending_accepted.run_id),
            )

        # Dry run identifies only old_run (never pending_accepted or recent_run).
        dry = await svc.prune_terminal_runs(older_than_days=30, dry_run=True)
        assert dry.dry_run is True
        assert dry.candidate_run_ids == (old_run.run_id,)
        assert dry.deleted_runs == 0
        assert await svc.persistence.runs.get(old_run.run_id) is not None

        # Apply deletes only old_run and its child rows cleanly with FKs enabled.
        applied = await svc.prune_terminal_runs(older_than_days=30, dry_run=False)
        assert applied.dry_run is False
        assert applied.deleted_runs == 1
        assert applied.deleted_child_rows > 0

        assert await svc.persistence.runs.get(old_run.run_id) is None
        assert await svc.persistence.runs.get(recent_run.run_id) is not None
        assert await svc.persistence.runs.get(pending_accepted.run_id) is not None

        integrity = await svc.check_database_integrity()
        assert integrity.ok is True
        assert integrity.foreign_key_violations == ()


@pytest.mark.integration
def test_cli_db_restore_and_prune_json(tmp_path: Path) -> None:
    src_db = tmp_path / "cli_src.sqlite3"
    backup_db = tmp_path / "cli_bkp.sqlite3"
    restored_db = tmp_path / "cli_restored.sqlite3"
    runner = CliRunner()
    app = _build_app()

    assert runner.invoke(app, ["init", "--db", str(src_db), "--json"]).exit_code == 0
    assert (
        runner.invoke(
            app, ["db", "backup", str(backup_db), "--db", str(src_db), "--json"]
        ).exit_code
        == 0
    )
    restore_res = runner.invoke(
        app, ["db", "restore", str(backup_db), "--db", str(restored_db), "--json"]
    )
    assert restore_res.exit_code == 0, restore_res.output
    assert json.loads(restore_res.output)["restored"] is True

    prune_res = runner.invoke(
        app, ["db", "prune", "--older-than-days", "30", "--db", str(restored_db), "--json"]
    )
    assert prune_res.exit_code == 0, prune_res.output
    payload = json.loads(prune_res.output)
    assert payload["dry_run"] is True
    assert payload["deleted_runs"] == 0
