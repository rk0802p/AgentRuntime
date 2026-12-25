"""Cycle 10 regression tests: fail-closed DENY precedence, fsync fault injection, restore/prune."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from agentruntime import Workflow
from agentruntime.application.configuration import RuntimeConfiguration
from agentruntime.application.service import ApplicationService
from agentruntime.exceptions import PersistenceError
from agentruntime.models.common import utc_now
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import StepType
from agentruntime.observability.exporters import LocalJsonSpanExporter
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.security.evaluator import AuthorizationRequest, PolicyEvaluator
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy


def _make_request(
    arguments: dict[str, Any],
    *,
    handler_name: str = "fs.write",
) -> AuthorizationRequest:
    return AuthorizationRequest(
        workflow_name="wf",
        step_id="s1",
        step_type=StepType.TOOL,
        handler_name=handler_name,
        handler_version="1.0.0",
        side_effect=SideEffectCategory.NON_IDEMPOTENT,
        arguments=arguments,
        argument_hash=hashlib.sha256(b"{}").hexdigest(),
    )


def _deeply_nested(depth: int, leaf: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"path": leaf}
    for _ in range(depth):
        node = {"nested": node}
    return node


def test_excessive_nesting_cannot_bypass_deny_rule_to_broader_allow(tmp_path: Path) -> None:
    """IMP-024: DENY rule with allowed_roots must NOT be skipped on depth overflow."""
    root = tmp_path / "sandbox"
    root.mkdir()
    policy = SecurityPolicy(
        policy_id="deny-plus-allow",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="deny-sandbox",
                effect=PolicyDecision.DENY,
                handler_names=("fs.write",),
                allowed_roots=(str(root),),
            ),
            PolicyRule(
                id="allow-broad",
                effect=PolicyDecision.ALLOW,
                handler_names=("fs.write",),
            ),
        ),
    )
    evaluator = PolicyEvaluator(policy)

    # Normal safe path inside root matches DENY rule and is denied.
    safe_result = evaluator.evaluate(_make_request({"path": str(root / "a.txt")}))
    assert safe_result.decision is PolicyDecision.DENY
    assert safe_result.rule_id == "deny-sandbox"

    # Deeply nested payload exceeding inspection depth MUST fail closed globally,
    # never fall through to allow-broad.
    deep_result = evaluator.evaluate(_make_request(_deeply_nested(20, str(root / "a.txt"))))
    assert deep_result.decision is PolicyDecision.DENY
    assert deep_result.rule_id == "global.path_inspection_depth"


def test_excessive_nesting_cannot_bypass_require_approval_to_broader_allow(
    tmp_path: Path,
) -> None:
    """IMP-024: REQUIRE_APPROVAL with allowed_roots fails closed on depth overflow."""
    root = tmp_path / "sandbox"
    root.mkdir()
    policy = SecurityPolicy(
        policy_id="approval-plus-allow",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="approve-sandbox",
                effect=PolicyDecision.REQUIRE_APPROVAL,
                handler_names=("fs.write",),
                allowed_roots=(str(root),),
            ),
            PolicyRule(
                id="allow-broad",
                effect=PolicyDecision.ALLOW,
                handler_names=("fs.write",),
            ),
        ),
    )
    evaluator = PolicyEvaluator(policy)
    result = evaluator.evaluate(_make_request(_deeply_nested(20, str(root / "b.txt"))))
    assert result.decision is PolicyDecision.DENY
    assert result.rule_id == "global.path_inspection_depth"


def test_durable_fsync_os_error_is_isolated_and_counted(tmp_path: Path) -> None:
    """Fault injection: os.fsync failure returns FAILURE without crashing caller."""
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult

    out = tmp_path / "spans.jsonl"
    exporter = LocalJsonSpanExporter(export_path=out, durable_fsync=True)

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("ok-span"):
        pass

    assert exporter.error_count == 0
    assert out.exists()

    with (
        patch("agentruntime.observability.exporters.os.fsync", side_effect=OSError("disk full")),
        tracer.start_as_current_span("fail-fsync-span"),
    ):
        pass

    assert exporter.error_count == 1
    assert exporter.export([]) is SpanExportResult.SUCCESS


@pytest.mark.asyncio
async def test_restore_rejects_corrupt_backup_without_modifying_target(tmp_path: Path) -> None:
    """Corrupt backup must leave an existing target database completely intact."""
    target_db = tmp_path / "target.db"
    corrupt_backup = tmp_path / "corrupt.db"
    corrupt_backup.write_bytes(b"NOT A SQLITE DATABASE" * 20)

    async with SQLiteDatabase(target_db) as db, db.transaction() as conn:
        await conn.execute("CREATE TABLE sentinel(k TEXT PRIMARY KEY, v TEXT)")
        await conn.execute("INSERT INTO sentinel(k, v) VALUES (?, ?)", ("sentinel", "intact"))

    with pytest.raises(PersistenceError, match=r"corrupt|integrity"):
        await SQLiteDatabase.restore_from(corrupt_backup, target_db, force=True)

    async with SQLiteDatabase(target_db) as db:
        rows = await db.fetch_all("SELECT v FROM sentinel WHERE k = ?", ("sentinel",))
        assert [row["v"] for row in rows] == ["intact"]


@pytest.mark.asyncio
async def test_prune_retires_idempotency_key_explicitly(tmp_path: Path) -> None:
    """Verify the documented contract: pruning retires run_submissions idempotency keys."""
    db_path = tmp_path / "prune_idem.db"
    policy = SecurityPolicy(
        policy_id="allow-all",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-noop",
                effect=PolicyDecision.ALLOW,
                handler_names=("noop",),
            ),
        ),
    )
    wf = Workflow.from_dict(
        {
            "name": "prune_idem_wf",
            "version": "1.0.0",
            "steps": [{"id": "s1", "type": "function", "function": "noop"}],
        }
    )

    async with ApplicationService(
        RuntimeConfiguration(database=db_path, security_policy=policy)
    ) as svc:
        svc.functions.register("noop", lambda _inp: {"ok": True})
        first = await svc.submit_run(wf.definition, idempotency_key="idem-key-1")
        # Duplicate before pruning returns the same run.
        dup = await svc.submit_run(wf.definition, idempotency_key="idem-key-1")
        assert dup.run_id == first.run_id

        old_ts = (utc_now() - timedelta(days=10)).isoformat()
        db = svc.persistence.db
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE runs SET status = 'succeeded', finished_at = ?, updated_at = ? "
                "WHERE run_id = ?",
                (old_ts, old_ts, first.run_id),
            )

        dry = await db.prune_terminal_runs(older_than_days=5, dry_run=True)
        assert dry.candidate_run_ids == (first.run_id,)
        assert dry.deleted_runs == 0

        real = await db.prune_terminal_runs(older_than_days=5, dry_run=False)
        assert real.deleted_runs == 1

        # After pruning, the retired idempotency key creates a fresh run.
        after = await svc.submit_run(wf.definition, idempotency_key="idem-key-1")
        assert after.run_id != first.run_id
