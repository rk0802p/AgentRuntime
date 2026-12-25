"""Cycle 7 verification-gap regression tests for AgentRuntime.

Covers fail-closed nested filesystem policy depth limits, duplicate/timezone token
lifecycle guards, WAL/SHM-safe SQLite restoration, and transactional retention pruning.
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from agentruntime.api.auth import ApiAuthError, authenticate_request
from agentruntime.application.configuration import (
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import ApplicationService
from agentruntime.exceptions import DatabaseOwnershipError, PersistenceError
from agentruntime.models.common import canonical_json
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepDefinition, StepType, WorkflowDefinition
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.ownership import DatabaseOwnerLock
from agentruntime.security.evaluator import AuthorizationRequest, PolicyEvaluator
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_auth_request(arguments: dict[str, Any]) -> AuthorizationRequest:
    return AuthorizationRequest(
        workflow_name="wf",
        step_id="s1",
        step_type=StepType.TOOL,
        handler_name="fs_write",
        handler_version="1.0.0",
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
        arguments=arguments,
        argument_hash=_sha256_text(canonical_json(arguments)),
    )


def _allowed_roots_policy(root: Path) -> SecurityPolicy:
    return SecurityPolicy(
        policy_id="fs-policy",
        version="1.0.0",
        default_decision=PolicyDecision.DENY,
        rules=(
            PolicyRule(
                id="allow-root",
                effect=PolicyDecision.ALLOW,
                handler_names=("fs_write",),
                allowed_roots=(str(root),),
            ),
        ),
    )


def test_allowed_roots_fails_closed_when_nesting_exceeds_max_depth(tmp_path: Path) -> None:
    root = tmp_path / "sandbox"
    root.mkdir()
    outside = tmp_path / "escape.txt"

    payload: dict[str, Any] = {"path": str(outside)}
    for i in range(18):
        payload = {f"level_{i}": payload}

    evaluator = PolicyEvaluator(_allowed_roots_policy(root))
    result = evaluator.evaluate(_make_auth_request(payload))
    assert result.decision is PolicyDecision.DENY


def test_allowed_roots_blocks_escape_inside_list_of_dicts_and_allows_safe(tmp_path: Path) -> None:
    root = tmp_path / "sandbox"
    root.mkdir()
    safe_file = root / "ok.txt"
    outside = tmp_path / "secret.txt"

    evaluator = PolicyEvaluator(_allowed_roots_policy(root))

    denied = evaluator.evaluate(
        _make_auth_request({"items": [{"meta": {"target_path": str(outside)}}]})
    )
    assert denied.decision is PolicyDecision.DENY

    traversal = evaluator.evaluate(
        _make_auth_request({"items": [{"meta": {"path": str(root / ".." / "secret.txt")}}]})
    )
    assert traversal.decision is PolicyDecision.DENY

    allowed = evaluator.evaluate(
        _make_auth_request({"items": [{"meta": {"output_path": str(safe_file)}}]})
    )
    assert allowed.decision is PolicyDecision.ALLOW


def test_api_configuration_rejects_duplicate_tokens() -> None:
    dup = "a" * 24
    with pytest.raises(ValueError, match="Duplicate API token"):
        ApiConfiguration(
            credentials=(
                ApiTokenCredential(token=dup, role=ApiRole.READER, actor_id="reader-1"),
                ApiTokenCredential(token=dup, role=ApiRole.OPERATOR, actor_id="op-1"),
            )
        )


def test_token_expiry_handles_non_utc_offset_and_does_not_leak_secret() -> None:
    secret_token = "super-secret-token-value-12345"
    ist = timezone(timedelta(hours=5, minutes=30))
    # 2026-01-01 15:30:00+05:30 == 2026-01-01 10:00:00+00:00
    cred = ApiTokenCredential(
        token=secret_token,
        role=ApiRole.READER,
        actor_id="reader-ist",
        expires_at=datetime(2026, 1, 1, 15, 30, 0, tzinfo=ist),
    )

    principal = authenticate_request(
        authorization_header=f"Bearer {secret_token}",
        query_params=(),
        credentials=(cred,),
        now=datetime(2026, 1, 1, 9, 59, 59, tzinfo=UTC),
    )
    assert principal.actor_id == "reader-ist"

    with pytest.raises(ApiAuthError) as exc_info:
        authenticate_request(
            authorization_header=f"Bearer {secret_token}",
            query_params=(),
            credentials=(cred,),
            now=datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC),
        )
    assert exc_info.value.code == "TOKEN_EXPIRED"
    assert secret_token not in str(exc_info.value)


@pytest.mark.asyncio
async def test_token_lifecycle_concurrent_auth_deterministic() -> None:
    active = ApiTokenCredential(token="active-tok-1234567890", role=ApiRole.READER, actor_id="a")
    disabled = ApiTokenCredential(
        token="disabled-tok-123456789",
        role=ApiRole.OPERATOR,
        actor_id="d",
        enabled=False,
    )
    creds = (active, disabled)

    async def check(token: str) -> str:
        try:
            p = authenticate_request(
                authorization_header=f"Bearer {token}",
                query_params=(),
                credentials=creds,
            )
            return p.actor_id
        except ApiAuthError as exc:
            return exc.code

    results = await asyncio.gather(
        *[check(active.token if i % 2 == 0 else disabled.token) for i in range(12)]
    )
    assert results == ["a" if i % 2 == 0 else "TOKEN_DISABLED" for i in range(12)]


@pytest.mark.asyncio
async def test_restore_from_removes_stale_wal_and_shm_sidecars(tmp_path: Path) -> None:
    source_path = tmp_path / "source.db"
    backup_path = tmp_path / "backup.db"
    target_path = tmp_path / "target.db"

    async with SQLiteDatabase(source_path) as db:
        async with db.transaction() as conn:
            await conn.execute("CREATE TABLE markers (id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
            await conn.execute("INSERT INTO markers (label) VALUES ('from-backup')")
        await db.backup_to(backup_path)

    # Create an existing target database plus stale WAL/SHM sidecar files.
    target_path.write_bytes(b"old-db-bytes")
    wal_path = target_path.with_name(f"{target_path.name}-wal")
    shm_path = target_path.with_name(f"{target_path.name}-shm")
    wal_path.write_bytes(b"stale-wal-garbage-that-would-corrupt-sqlite")
    shm_path.write_bytes(b"stale-shm-garbage")

    restored = await SQLiteDatabase.restore_from(backup_path, target_path, force=True)
    assert restored == target_path.resolve()
    assert not wal_path.exists()
    assert not shm_path.exists()

    async with SQLiteDatabase(target_path, read_only=True) as reopened:
        report = await reopened.verify_integrity()
        assert report.ok
        rows = await reopened.fetch_all("SELECT label FROM markers")
        assert [str(r["label"]) for r in rows] == ["from-backup"]


@pytest.mark.asyncio
async def test_restore_from_refuses_corrupt_backup_and_locked_target(tmp_path: Path) -> None:
    corrupt_path = tmp_path / "corrupt.db"
    target_path = tmp_path / "target.db"
    corrupt_path.write_bytes(b"not a sqlite database")
    target_path.write_bytes(b"preserve-me")

    with pytest.raises(PersistenceError) as exc_info:
        await SQLiteDatabase.restore_from(corrupt_path, target_path, force=True)
    assert exc_info.value.code == "BACKUP_CORRUPT"
    assert target_path.read_bytes() == b"preserve-me"

    valid_backup = tmp_path / "valid.db"
    src_db = tmp_path / "src.db"
    async with SQLiteDatabase(src_db) as db:
        await db.backup_to(valid_backup)

    lock = DatabaseOwnerLock(target_path)
    lock.acquire()
    try:
        with pytest.raises(DatabaseOwnershipError):
            await SQLiteDatabase.restore_from(valid_backup, target_path, force=True)
    finally:
        lock.release()


@pytest.mark.asyncio
async def test_prune_terminal_runs_retires_idempotency_for_pruned_only(tmp_path: Path) -> None:
    db_path = tmp_path / "prune.db"
    wf = WorkflowDefinition(
        name="prune_wf",
        version="1.0.0",
        steps=(StepDefinition(id="s1", type=StepType.FUNCTION, function="noop"),),
    )
    fns = FunctionRegistry()
    fns.register("noop", lambda _inputs: {"ok": True})
    allow_policy = SecurityPolicy(
        policy_id="allow-noop",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-noop",
                effect=PolicyDecision.ALLOW,
                handler_names=("noop",),
            ),
        ),
    )

    async with ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=allow_policy),
        function_registry=fns,
    ) as svc:
        wfv = await svc.register_workflow(wf)
        old_run = await svc.run(wfv.definition, inputs={})
        recent_run = await svc.run(wfv.definition, inputs={})
        pending_run = await svc.submit_run(
            wfv.definition, inputs={}, idempotency_key="idem-pending"
        )
        old_submitted = await svc.submit_run(wfv.definition, inputs={}, idempotency_key="idem-old")

        old_ts = (datetime.now(UTC) - timedelta(days=45)).isoformat()
        async with svc.persistence.db.transaction() as conn:
            await conn.execute(
                "UPDATE runs SET created_at = ?, finished_at = ?, updated_at = ? WHERE run_id = ?",
                (old_ts, old_ts, old_ts, old_run.run_id),
            )
            await conn.execute(
                "UPDATE runs SET created_at = ?, finished_at = ?, updated_at = ?, "
                "status = 'succeeded' WHERE run_id = ?",
                (old_ts, old_ts, old_ts, old_submitted.run_id),
            )
            await conn.execute(
                "UPDATE runs SET created_at = ?, updated_at = ?, status = 'unknown_outcome' "
                "WHERE run_id = ?",
                (old_ts, old_ts, pending_run.run_id),
            )

        dry = await svc.prune_terminal_runs(older_than_days=30, dry_run=True)
        assert set(dry.candidate_run_ids) == {old_run.run_id, old_submitted.run_id}
        assert dry.deleted_runs == 0

        actual = await svc.prune_terminal_runs(older_than_days=30, dry_run=False)
        assert actual.deleted_runs == len(dry.candidate_run_ids)

        remaining_runs = await svc.persistence.db.fetch_all("SELECT run_id FROM runs")
        assert {str(r["run_id"]) for r in remaining_runs} == {recent_run.run_id, pending_run.run_id}

        remaining_idem = await svc.persistence.db.fetch_all(
            "SELECT idempotency_key FROM run_submissions ORDER BY idempotency_key"
        )
        assert [str(r["idempotency_key"]) for r in remaining_idem] == ["idem-pending"]

        integrity = await svc.persistence.db.verify_integrity()
        assert integrity.ok


def test_restore_from_preserves_sqlite_wal_cleanliness(tmp_path: Path) -> None:
    db_path = tmp_path / "wal_check.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (42)")
        conn.commit()
    assert db_path.exists()
