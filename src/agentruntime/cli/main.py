"""Typer command-line interface sharing ``ApplicationService`` with SDK and API."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Coroutine
from pathlib import Path
from typing import Annotated, Any, TypeVar

from agentruntime import __version__
from agentruntime.application.configuration import (
    DEFAULT_DATABASE_PATH,
    ApiConfiguration,
    ApiRole,
    ApiTokenCredential,
    RuntimeConfiguration,
)
from agentruntime.application.service import (
    ApplicationService,
    ResourceNotFoundError,
    detect_dependencies,
)
from agentruntime.cli.exit_codes import ExitCode
from agentruntime.cli.formatting import emit_error, emit_json, emit_table
from agentruntime.exceptions import (
    AgentRuntimeError,
    ApprovalError,
    DatabaseOwnershipError,
    PersistenceError,
    PolicyError,
    WorkflowValidationError,
)
from agentruntime.models.execution import RunStatus
from agentruntime.replay.models import ReplayMode
from agentruntime.sdk.workflow import Workflow

try:
    import typer
except ImportError as _exc:  # pragma: no cover - verified in isolation test
    typer = None  # type: ignore[assignment]
    _IMPORT_ERROR: ImportError | None = _exc
else:
    _IMPORT_ERROR = None

_T = TypeVar("_T")


def _run_async(coro: Coroutine[Any, Any, _T]) -> _T:
    return asyncio.run(coro)


def _exit_for_exception(exc: BaseException, *, as_json: bool) -> None:
    if isinstance(exc, DatabaseOwnershipError):
        emit_error(exc.code, exc.message, as_json=as_json)
        raise typer.Exit(code=int(ExitCode.OWNERSHIP_CONFLICT))
    if isinstance(exc, ResourceNotFoundError):
        emit_error(exc.code, exc.message, as_json=as_json)
        raise typer.Exit(code=int(ExitCode.NOT_FOUND))
    if isinstance(exc, (PolicyError, ApprovalError)):
        emit_error(exc.code, exc.message, as_json=as_json)
        raise typer.Exit(code=int(ExitCode.PERMISSION_DENIED))
    if isinstance(exc, WorkflowValidationError):
        emit_error(exc.code, exc.message, as_json=as_json)
        raise typer.Exit(code=int(ExitCode.VALIDATION_ERROR))
    if isinstance(exc, PersistenceError):
        if exc.code == "DATABASE_NOT_FOUND":
            emit_error(exc.code, exc.message, as_json=as_json)
            raise typer.Exit(code=int(ExitCode.NOT_FOUND))
        emit_error(exc.code, exc.message, as_json=as_json)
        raise typer.Exit(code=int(ExitCode.RUNTIME_UNAVAILABLE))
    if isinstance(exc, AgentRuntimeError):
        emit_error(exc.code, exc.message, as_json=as_json)
        raise typer.Exit(code=int(ExitCode.EXECUTION_ERROR))
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        emit_error("INVALID_INPUT", str(exc), as_json=as_json)
        raise typer.Exit(code=int(ExitCode.INVALID_USAGE))
    raise exc


def _version_callback(value: bool) -> None:
    if value:
        sys.stdout.write(f"agentruntime {__version__}\n")
        raise typer.Exit(code=int(ExitCode.SUCCESS))


def _build_app() -> Any:
    assert typer is not None
    app = typer.Typer(
        name="agentruntime",
        help="Local-first durable execution engine for AI agents and workflows.",
        no_args_is_help=True,
    )
    db_app = typer.Typer(help="Database setup and integrity checks.")
    wf_app = typer.Typer(help="Workflow validation, registration, and inspection.")
    run_app = typer.Typer(help="Execution submission, inspection, resume, and cancellation.")
    approval_app = typer.Typer(help="Trusted human-in-the-loop approval review and decisions.")
    events_app = typer.Typer(help="Execution event inspection.")
    trace_app = typer.Typer(help="Trace correlation export.")
    metrics_app = typer.Typer(help="Persisted runtime metrics.")

    app.add_typer(db_app, name="db")
    app.add_typer(wf_app, name="workflow")
    app.add_typer(run_app, name="run")
    app.add_typer(approval_app, name="approval")
    app.add_typer(events_app, name="events")
    app.add_typer(trace_app, name="trace")
    app.add_typer(metrics_app, name="metrics")

    @app.callback()
    def _root_callback(
        version: Annotated[
            bool,
            typer.Option(
                "--version",
                help="Show AgentRuntime version and exit.",
                callback=_version_callback,
                is_eager=True,
            ),
        ] = False,
    ) -> None:
        _ = version

    # ------------------------------------------------------------------
    # Setup & Diagnostics
    # ------------------------------------------------------------------

    @app.command("init")
    def init_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Initialize the local AgentRuntime SQLite database and schema migrations."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                report = await svc.check_database_integrity()
                return {
                    "database": str(svc.db_path),
                    "integrity_ok": report.ok,
                    "version": __version__,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Initialized database: {payload['database']} "
                f"(integrity_ok={payload['integrity_ok']})"
            )

    @app.command("doctor")
    def doctor_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Report Python version, optional extras, and database status."""
        deps = detect_dependencies()
        payload = {
            "version": __version__,
            "python": sys.version.split()[0],
            "database": str(db),
            "database_exists": db.exists(),
            "dependencies": {
                "cli": deps.cli,
                "api": deps.api,
                "mcp": deps.mcp,
                "otel": deps.otel,
            },
        }
        if json_output:
            emit_json(payload)
        else:
            emit_table(
                "AgentRuntime Doctor",
                ("Check", "Value"),
                (
                    ("version", payload["version"]),
                    ("python", payload["python"]),
                    ("database", payload["database"]),
                    ("database_exists", payload["database_exists"]),
                    ("extra:cli", deps.cli),
                    ("extra:api", deps.api),
                    ("extra:mcp", deps.mcp),
                    ("extra:otel", deps.otel),
                ),
            )

    @db_app.command("check")
    def db_check_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Run read-only SQLite structural and foreign-key integrity checks."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                report = await svc.check_database_integrity()
                return {
                    "database": str(svc.db_path),
                    "ok": report.ok,
                    "integrity_messages": list(report.integrity_messages),
                    "foreign_key_violations": len(report.foreign_key_violations),
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Database check ok={payload['ok']} "
                f"(fk_violations={payload['foreign_key_violations']})"
            )
        if not payload["ok"]:
            raise typer.Exit(code=int(ExitCode.RUNTIME_UNAVAILABLE))

    @db_app.command("backup")
    def db_backup_cmd(
        destination: Annotated[Path, typer.Argument(help="Destination SQLite backup file path.")],
        db: Annotated[Path, typer.Option("--db", help="Source SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Create a consistent, integrity-checked online SQLite backup."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                backup_path = await svc.backup_database(destination)
                return {
                    "source": str(svc.db_path),
                    "destination": str(backup_path),
                    "integrity_ok": True,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Backed up {payload['source']} -> {payload['destination']} (ok=True)")

    @db_app.command("restore")
    def db_restore_cmd(
        backup_file: Annotated[Path, typer.Argument(help="Source SQLite backup file path.")],
        db: Annotated[Path, typer.Option("--db", help="Target SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        force: Annotated[
            bool,
            typer.Option("--force", help="Overwrite an existing target database."),
        ] = False,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Verify and atomically restore a SQLite backup file."""
        from agentruntime.persistence.database import SQLiteDatabase

        async def _op() -> dict[str, Any]:
            restored = await SQLiteDatabase.restore_from(backup_file, db, force=force)
            return {
                "backup": str(backup_file.resolve()),
                "database": str(restored),
                "restored": True,
            }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Restored {payload['backup']} -> {payload['database']}")

    @db_app.command("prune")
    def db_prune_cmd(
        older_than_days: Annotated[
            int,
            typer.Option("--older-than-days", min=0, help="Prune terminal runs older than N days."),
        ] = 30,
        apply: Annotated[
            bool,
            typer.Option("--apply", help="Actually delete eligible runs (default is dry-run)."),
        ] = False,
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Safely prune old terminal runs (dry-run by default)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(
                RuntimeConfiguration(database=db, read_only=not apply)
            ) as svc:
                report = await svc.prune_terminal_runs(
                    older_than_days=older_than_days,
                    dry_run=not apply,
                )
                return {
                    "dry_run": report.dry_run,
                    "cutoff_iso": report.cutoff_iso,
                    "candidate_runs": len(report.candidate_run_ids),
                    "deleted_runs": report.deleted_runs,
                    "deleted_child_rows": report.deleted_child_rows,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            mode = "DRY RUN" if payload["dry_run"] else "APPLIED"
            typer.echo(
                f"Prune ({mode}): candidates={payload['candidate_runs']} "
                f"deleted_runs={payload['deleted_runs']} "
                f"deleted_child_rows={payload['deleted_child_rows']}"
            )

    # ------------------------------------------------------------------
    # Workflows
    # ------------------------------------------------------------------

    @wf_app.command("validate")
    def workflow_validate_cmd(
        workflow_file: Annotated[Path, typer.Argument(help="Path to JSON workflow file.")],
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Validate a canonical JSON workflow definition structurally."""
        try:
            wf = Workflow.from_file(workflow_file)
            svc = ApplicationService()
            order = svc.validate_workflow(wf.definition, check_registrations=False)
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        payload = {
            "valid": True,
            "name": wf.name,
            "version": wf.version,
            "definition_hash": wf.definition_hash(),
            "topological_order": order,
        }
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Valid workflow {wf.name}@{wf.version} ({len(order)} steps)")

    @wf_app.command("register")
    def workflow_register_cmd(
        workflow_file: Annotated[Path, typer.Argument(help="Path to JSON workflow file.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Register an immutable workflow version in SQLite."""

        async def _op() -> dict[str, Any]:
            wf = Workflow.from_file(workflow_file)
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                wfv = await svc.register_workflow(wf.definition)
                return {
                    "workflow_version_id": wfv.id,
                    "name": wfv.name,
                    "version": wfv.version,
                    "definition_hash": wfv.definition_hash,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Registered {payload['name']}@{payload['version']} "
                f"as {payload['workflow_version_id']}"
            )

    @wf_app.command("list")
    def workflow_list_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        limit: Annotated[int, typer.Option("--limit", help="Maximum rows to return.")] = 50,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """List registered immutable workflow versions (read-only)."""

        async def _op() -> list[dict[str, Any]]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                items = await svc.list_workflows(limit=limit)
                return [
                    {
                        "workflow_version_id": w.workflow_version_id,
                        "name": w.name,
                        "version": w.version,
                        "step_count": w.step_count,
                        "definition_hash": w.definition_hash,
                    }
                    for w in items
                ]

        try:
            items = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json({"workflows": items})
        else:
            emit_table(
                "Registered Workflows",
                ("ID", "Name", "Version", "Steps"),
                [
                    (i["workflow_version_id"], i["name"], i["version"], i["step_count"])
                    for i in items
                ],
            )

    @wf_app.command("inspect")
    def workflow_inspect_cmd(
        workflow_id: Annotated[str, typer.Argument(help="Workflow version ID or name.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Inspect a registered workflow definition (read-only)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                wfv = await svc.get_workflow(workflow_id)
                return {
                    "workflow_version_id": wfv.id,
                    "name": wfv.name,
                    "version": wfv.version,
                    "definition_hash": wfv.definition_hash,
                    "steps": [
                        {
                            "id": s.id,
                            "type": s.type.value,
                            "depends_on": [d.step_id for d in s.depends_on],
                        }
                        for s in wfv.definition.steps
                    ],
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"{payload['name']}@{payload['version']} ({payload['workflow_version_id']}) "
                f"- {len(payload['steps'])} steps"
            )

    # ------------------------------------------------------------------
    # Executions
    # ------------------------------------------------------------------

    @run_app.command("start")
    def run_start_cmd(
        workflow_file: Annotated[Path, typer.Argument(help="Path to JSON workflow file.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        inputs_json: Annotated[
            str, typer.Option("--inputs", help="JSON object of workflow inputs.")
        ] = "{}",
        idempotency_key: Annotated[
            str | None, typer.Option("--idempotency-key", help="Durable submission key.")
        ] = None,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Durably accept a workflow run (requires registered handlers to execute)."""

        async def _op() -> dict[str, Any]:
            inputs = json.loads(inputs_json)
            if not isinstance(inputs, dict):
                raise ValueError("--inputs must be a JSON object.")
            wf = Workflow.from_file(workflow_file)
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                accepted = await svc.submit_run(
                    wf.definition,
                    inputs=inputs,
                    idempotency_key=idempotency_key,
                )
                return {
                    "run_id": accepted.run_id,
                    "workflow_version_id": accepted.workflow_version_id,
                    "status": accepted.status.value,
                    "deduplicated": accepted.deduplicated,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Accepted run {payload['run_id']} (status={payload['status']})")

    @run_app.command("list")
    def run_list_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        status: Annotated[str | None, typer.Option("--status", help="Filter by status.")] = None,
        limit: Annotated[int, typer.Option("--limit", help="Maximum rows to return.")] = 50,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """List persisted workflow runs (read-only)."""

        async def _op() -> list[dict[str, Any]]:
            status_enum = RunStatus(status) if status is not None else None
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                items = await svc.list_runs(status=status_enum, limit=limit)
                return [
                    {
                        "run_id": r.run_id,
                        "workflow_name": r.workflow_name,
                        "workflow_version": r.workflow_version,
                        "status": r.status.value,
                        "error_code": r.error_code,
                    }
                    for r in items
                ]

        try:
            items = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json({"runs": items})
        else:
            emit_table(
                "Workflow Runs",
                ("Run ID", "Workflow", "Status", "Error"),
                [
                    (
                        i["run_id"],
                        f"{i['workflow_name']}@{i['workflow_version']}",
                        i["status"],
                        i["error_code"] or "",
                    )
                    for i in items
                ],
            )

    @run_app.command("inspect")
    def run_inspect_cmd(
        run_id: Annotated[str, typer.Argument(help="Run identifier.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Inspect persisted state and redacted outputs for a workflow run (read-only)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                ins = await svc.inspect_run(run_id, redact=True)
                return {
                    "run_id": ins.run_id,
                    "status": ins.status.value,
                    "workflow_name": ins.workflow_name,
                    "workflow_version": ins.workflow_version,
                    "workflow_hash": ins.workflow_hash,
                    "correlation_id": ins.correlation_id,
                    "step_count": len(ins.steps),
                    "attempt_count": len(ins.attempts),
                    "event_count": len(ins.events),
                    "steps": [
                        {
                            "step_id": s.step_id,
                            "status": s.status.value,
                            "attempt_count": s.attempt_count,
                            "output": s.output,
                            "error_code": s.error_code,
                        }
                        for s in ins.steps
                    ],
                    "terminal_error_code": ins.terminal_error_code,
                    "terminal_error_message": ins.terminal_error_message,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Run {payload['run_id']} "
                f"({payload['workflow_name']}@{payload['workflow_version']}) "
                f"status={payload['status']} steps={payload['step_count']} "
                f"events={payload['event_count']}"
            )

    @run_app.command("resume")
    def run_resume_cmd(
        run_id: Annotated[str, typer.Argument(help="Run identifier to resume.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Resume an interrupted or eligible run (acquires database ownership)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                res = await svc.resume_run(run_id)
                return {
                    "run_id": res.run_id,
                    "status": res.status.value,
                    "error_count": len(res.errors),
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Resumed {payload['run_id']} -> status={payload['status']}")

    @run_app.command("cancel")
    def run_cancel_cmd(
        run_id: Annotated[str, typer.Argument(help="Run identifier to cancel.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        reason: Annotated[
            str, typer.Option("--reason", help="Reason recorded in durable cancellation event.")
        ] = "Cancelled via CLI.",
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Durably request cooperative cancellation for a run."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                await svc.cancel_run(run_id, reason=reason)
                return {"run_id": run_id, "cancellation_requested": True, "reason": reason}

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Cancellation requested for {run_id}")

    # ------------------------------------------------------------------
    # Approvals (trusted operator interface)
    # ------------------------------------------------------------------

    @approval_app.command("list")
    def approval_list_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        run_id: Annotated[str | None, typer.Option("--run-id", help="Filter by run ID.")] = None,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """List pending human approval requests (read-only)."""

        async def _op() -> list[dict[str, Any]]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                items = await svc.list_pending_approvals(run_id=run_id)
                return [
                    {
                        "approval_id": r.request.approval_id,
                        "run_id": r.request.run_id,
                        "tool_name": r.request.tool_name,
                        "tool_version": r.request.tool_version,
                        "argument_hash": r.request.argument_hash,
                        "policy_version": r.request.policy_version,
                        "status": r.request.status.value,
                        "expires_at": r.request.expires_at.isoformat(),
                    }
                    for r in items
                ]

        try:
            items = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json({"pending_approvals": items})
        else:
            emit_table(
                "Pending Approvals",
                ("Approval ID", "Run ID", "Tool", "Expires At"),
                [(i["approval_id"], i["run_id"], i["tool_name"], i["expires_at"]) for i in items],
            )

    @approval_app.command("inspect")
    def approval_inspect_cmd(
        approval_id: Annotated[str, typer.Argument(help="Approval request ID.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Inspect exact details of a persisted approval request (read-only)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                rec = await svc.get_approval(approval_id)
                req = rec.request
                return {
                    "approval_id": req.approval_id,
                    "run_id": req.run_id,
                    "step_run_id": req.step_run_id,
                    "logical_operation_id": req.logical_operation_id,
                    "tool_name": req.tool_name,
                    "tool_version": req.tool_version,
                    "argument_hash": req.argument_hash,
                    "summary": rec.summary,
                    "policy_id": rec.policy_id,
                    "policy_version": req.policy_version,
                    "status": req.status.value,
                    "reason": req.reason,
                    "expires_at": req.expires_at.isoformat(),
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Approval {payload['approval_id']} run={payload['run_id']} "
                f"tool={payload['tool_name']}@{payload['tool_version']} "
                f"hash={payload['argument_hash'][:16]}... status={payload['status']}"
            )

    @approval_app.command("approve")
    def approval_approve_cmd(
        approval_id: Annotated[str, typer.Argument(help="Approval request ID.")],
        decided_by: Annotated[str, typer.Option("--actor", help="Trusted operator identity.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        note: Annotated[str | None, typer.Option("--note", help="Decision note.")] = None,
        yes: Annotated[
            bool, typer.Option("--yes", help="Confirm non-interactive approval.")
        ] = False,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Atomically approve an exact pending operation (trusted operator only)."""
        if not yes and not json_output:
            confirmed = typer.confirm(f"Approve exact operation '{approval_id}'?")
            if not confirmed:
                raise typer.Exit(code=int(ExitCode.INVALID_USAGE))
        if not yes and json_output:
            emit_error(
                "CONFIRMATION_REQUIRED",
                "Non-interactive JSON approval requires --yes.",
                as_json=True,
            )
            raise typer.Exit(code=int(ExitCode.INVALID_USAGE))

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                rec = await svc.approve_request(approval_id, decided_by=decided_by, note=note)
                return {
                    "approval_id": rec.request.approval_id,
                    "status": rec.request.status.value,
                    "decided_by": rec.request.decided_by,
                    "argument_hash": rec.request.argument_hash,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Approved {payload['approval_id']} by {payload['decided_by']}")

    @approval_app.command("reject")
    def approval_reject_cmd(
        approval_id: Annotated[str, typer.Argument(help="Approval request ID.")],
        decided_by: Annotated[str, typer.Option("--actor", help="Trusted operator identity.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        note: Annotated[str | None, typer.Option("--note", help="Decision note.")] = None,
        yes: Annotated[
            bool, typer.Option("--yes", help="Confirm non-interactive rejection.")
        ] = False,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Atomically reject a pending operation (trusted operator only)."""
        if not yes and not json_output:
            confirmed = typer.confirm(f"Reject operation '{approval_id}'?")
            if not confirmed:
                raise typer.Exit(code=int(ExitCode.INVALID_USAGE))
        if not yes and json_output:
            emit_error(
                "CONFIRMATION_REQUIRED",
                "Non-interactive JSON rejection requires --yes.",
                as_json=True,
            )
            raise typer.Exit(code=int(ExitCode.INVALID_USAGE))

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db)) as svc:
                rec = await svc.reject_request(approval_id, decided_by=decided_by, note=note)
                return {
                    "approval_id": rec.request.approval_id,
                    "status": rec.request.status.value,
                    "decided_by": rec.request.decided_by,
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(f"Rejected {payload['approval_id']} by {payload['decided_by']}")

    # ------------------------------------------------------------------
    # Observability & Replay (read-only, side-effect-free)
    # ------------------------------------------------------------------

    @events_app.command("list")
    def events_list_cmd(
        run_id: Annotated[str, typer.Argument(help="Run identifier.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        from_sequence: Annotated[int | None, typer.Option("--from-seq")] = None,
        limit: Annotated[int, typer.Option("--limit")] = 100,
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """List redacted chronological execution events (read-only)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                page = await svc.list_events(run_id, from_sequence=from_sequence, limit=limit)
                return {
                    "run_id": page.run_id,
                    "total_matching": page.total_matching,
                    "offset": page.offset,
                    "limit": page.limit,
                    "events": [
                        {
                            "sequence": ev.sequence,
                            "event_type": ev.event_type.value,
                            "step_id": ev.step_id,
                            "timestamp": ev.timestamp.isoformat(),
                            "payload": ev.payload,
                        }
                        for ev in page.events
                    ],
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            emit_table(
                f"Events for {run_id}",
                ("Seq", "Type", "Step", "Timestamp"),
                [
                    (e["sequence"], e["event_type"], e["step_id"] or "", e["timestamp"])
                    for e in payload["events"]
                ],
            )

    @trace_app.command("export")
    def trace_export_cmd(
        run_id: Annotated[str, typer.Argument(help="Run identifier.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Export persisted trace correlation metadata for a run (read-only)."""

        async def _op() -> dict[str, Any]:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                return await svc.get_run_trace(run_id)

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Trace for {run_id}: {len(payload['trace_segments'])} segments "
                f"(correlation_id={payload['correlation_id']})"
            )

    @metrics_app.command("show")
    def metrics_show_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Display runtime metrics computed from authoritative SQLite tables."""

        async def _op() -> Any:
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                return await svc.get_persisted_metrics()

        try:
            metrics = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(metrics)
        else:
            emit_table(
                "Persisted Runtime Metrics",
                ("Metric", "Value"),
                (
                    ("runs_created", metrics.runs_created),
                    ("terminal_runs", metrics.terminal_runs),
                    ("successful_runs", metrics.successful_runs),
                    ("failed_runs", metrics.failed_runs),
                    ("cancelled_runs", metrics.cancelled_runs),
                    ("runs_waiting_approval", metrics.runs_waiting_approval),
                    ("total_attempts", metrics.total_attempts),
                    ("retried_operations", metrics.retried_operations),
                ),
            )

    @app.command("replay")
    def replay_cmd(
        run_id: Annotated[str, typer.Argument(help="Run identifier to replay.")],
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        mode: Annotated[
            str, typer.Option("--mode", help="Replay mode: metadata_only or full_structured.")
        ] = "full_structured",
        json_output: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    ) -> None:
        """Replay a historical run strictly read-only with zero live side effects."""

        async def _op() -> dict[str, Any]:
            replay_mode = ReplayMode(mode)
            async with ApplicationService(RuntimeConfiguration(database=db, read_only=True)) as svc:
                report = await svc.replay_run(run_id, mode=replay_mode)
                return {
                    "run_id": report.run_id,
                    "workflow_name": report.workflow_name,
                    "workflow_version": report.workflow_version,
                    "verification_status": report.verification_status.value,
                    "events_processed": report.events_processed,
                    "recorded_model_calls": report.recorded_model_calls,
                    "recorded_tool_calls": report.recorded_tool_calls,
                    "live_model_calls": report.live_model_calls,
                    "live_tool_calls": report.live_tool_calls,
                    "mcp_connections": report.mcp_connections,
                    "state_matches": report.state_matches,
                    "missing_records": list(report.missing_records),
                    "inconsistencies": list(report.inconsistencies),
                }

        try:
            payload = _run_async(_op())
        except Exception as exc:
            _exit_for_exception(exc, as_json=json_output)
            return
        if json_output:
            emit_json(payload)
        else:
            typer.echo(
                f"Replay {payload['run_id']}: {payload['verification_status']} "
                f"(events={payload['events_processed']}, live_calls=0, "
                f"state_matches={payload['state_matches']})"
            )

    # ------------------------------------------------------------------
    # Local REST API server
    # ------------------------------------------------------------------

    def _load_api_credentials() -> list[ApiTokenCredential]:
        creds: list[ApiTokenCredential] = []
        op_token = os.environ.get("AGENTRUNTIME_OPERATOR_TOKEN")
        ex_token = os.environ.get("AGENTRUNTIME_EXECUTOR_TOKEN")
        rd_token = os.environ.get("AGENTRUNTIME_READER_TOKEN")
        if op_token:
            creds.append(
                ApiTokenCredential(token=op_token, role=ApiRole.OPERATOR, actor_id="local-operator")
            )
        if ex_token:
            creds.append(
                ApiTokenCredential(token=ex_token, role=ApiRole.EXECUTOR, actor_id="local-executor")
            )
        if rd_token:
            creds.append(
                ApiTokenCredential(token=rd_token, role=ApiRole.READER, actor_id="local-reader")
            )
        return creds

    @app.command("serve")
    def serve_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        host: Annotated[str, typer.Option("--host", help="Bind host (default loopback).")] = (
            "127.0.0.1"
        ),
        port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8000,
    ) -> None:
        """Start the local REST API server (requires ``agentruntime[api]``)."""
        try:
            import uvicorn

            from agentruntime.api.app import create_app
        except ImportError as exc:
            emit_error(
                "OPTIONAL_DEPENDENCY_MISSING",
                f"API extra not installed ({exc}). Install with: pip install agentruntime[api]",
            )
            raise typer.Exit(code=int(ExitCode.RUNTIME_UNAVAILABLE)) from None

        creds = _load_api_credentials()
        if not creds:
            emit_error(
                "AUTH_NOT_CONFIGURED",
                "Configure at least one token env var: AGENTRUNTIME_OPERATOR_TOKEN, "
                "AGENTRUNTIME_EXECUTOR_TOKEN, or AGENTRUNTIME_READER_TOKEN (min 16 chars).",
            )
            raise typer.Exit(code=int(ExitCode.INVALID_USAGE))

        api_cfg = ApiConfiguration(host=host, port=port, credentials=tuple(creds))
        svc = ApplicationService(RuntimeConfiguration(database=db))
        fastapi_app = create_app(svc, api_config=api_cfg, manage_service_lifecycle=True)
        uvicorn.run(fastapi_app, host=host, port=port, log_level="info")

    @app.command("studio")
    def studio_cmd(
        db: Annotated[Path, typer.Option("--db", help="SQLite database path.")] = (
            DEFAULT_DATABASE_PATH
        ),
        host: Annotated[str, typer.Option("--host", help="Bind host (default loopback).")] = (
            "127.0.0.1"
        ),
        port: Annotated[int, typer.Option("--port", help="Bind port.")] = 8000,
        dist_dir: Annotated[
            Path | None,
            typer.Option(
                "--dist-dir",
                help="Path to built Studio dist directory (auto-detects optional package).",
            ),
        ] = None,
    ) -> None:
        """Serve the REST API and prebuilt Studio SPA from one local origin."""
        try:
            import uvicorn

            from agentruntime.api.app import create_app
        except ImportError as exc:
            emit_error(
                "OPTIONAL_DEPENDENCY_MISSING",
                f"API extra not installed ({exc}). Install with: pip install agentruntime[api]",
            )
            raise typer.Exit(code=int(ExitCode.RUNTIME_UNAVAILABLE)) from None

        resolved_dist_dir = dist_dir
        if resolved_dist_dir is None:
            try:
                import importlib

                studio_pkg = importlib.import_module("agentruntime_studio")
                pkg_dist = studio_pkg.get_dist_dir()
                if isinstance(pkg_dist, Path) and pkg_dist.is_dir():
                    resolved_dist_dir = pkg_dist
            except ImportError:
                resolved_dist_dir = None
        if resolved_dist_dir is None:
            resolved_dist_dir = Path("studio") / "dist"

        if not resolved_dist_dir.is_dir() or not (resolved_dist_dir / "index.html").is_file():
            emit_error(
                "STUDIO_DIST_MISSING",
                f"Prebuilt Studio assets not found at '{resolved_dist_dir}'. "
                "Install the optional agentruntime-studio wheel, build with "
                "'cd studio && npm run build', or pass --dist-dir.",
            )
            raise typer.Exit(code=int(ExitCode.NOT_FOUND))

        creds = _load_api_credentials()
        if not creds:
            emit_error(
                "AUTH_NOT_CONFIGURED",
                "Configure at least one token env var: AGENTRUNTIME_OPERATOR_TOKEN, "
                "AGENTRUNTIME_EXECUTOR_TOKEN, or AGENTRUNTIME_READER_TOKEN (min 16 chars).",
            )
            raise typer.Exit(code=int(ExitCode.INVALID_USAGE))

        api_cfg = ApiConfiguration(host=host, port=port, credentials=tuple(creds))
        svc = ApplicationService(RuntimeConfiguration(database=db))
        fastapi_app = create_app(
            svc,
            api_config=api_cfg,
            manage_service_lifecycle=True,
            studio_dist_dir=resolved_dist_dir,
        )
        uvicorn.run(fastapi_app, host=host, port=port, log_level="info")

    return app


app: Any = _build_app() if typer is not None else None


def main() -> None:
    """Console script entry point for ``agentruntime``."""
    if typer is None or app is None:
        emit_error(
            "OPTIONAL_DEPENDENCY_MISSING",
            "CLI dependencies are not installed. Install with: pip install agentruntime[cli]",
        )
        raise SystemExit(int(ExitCode.RUNTIME_UNAVAILABLE))
    app()


if __name__ == "__main__":
    main()
