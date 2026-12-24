"""Read-only, side-effect-free historical replay engine."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from agentruntime.exceptions import PersistenceError
from agentruntime.observability.inspection import ExecutionInspector
from agentruntime.persistence.database import SQLiteDatabase
from agentruntime.persistence.repositories import SQLitePersistence
from agentruntime.replay.errors import ReplayError
from agentruntime.replay.models import (
    ReplayMode,
    ReplayReport,
    ReplayVerificationStatus,
)
from agentruntime.replay.verifier import verify_and_build_replay_report


class ReplayEngine:
    """Reconstructs and verifies historical workflow runs with zero live side effects.

    Architectural guarantees:
    - Does not accept or reference ``ModelProvider``, ``ToolRegistry``, ``MCPClient``,
      or ``ExecutionEngine``.
    - When given a ``db_path``, opens SQLite strictly with ``read_only=True`` so it
      never acquires executor ownership or mutates the execution database.
    - Never invokes external handlers, models, or subprocesses.
    """

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        persistence: SQLitePersistence | None = None,
        extra_secrets: Sequence[str] = (),
    ) -> None:
        if db_path is None and persistence is None:
            raise ReplayError(
                "ReplayEngine requires either db_path or persistence.",
                code="REPLAY_CONFIG_ERROR",
            )
        self._db_path = Path(db_path) if db_path is not None else None
        self._persistence = persistence
        self._extra_secrets = tuple(extra_secrets)

    async def replay(
        self,
        run_id: str,
        *,
        mode: ReplayMode = ReplayMode.FULL_RECORDED,
        redact: bool = True,
    ) -> ReplayReport:
        """Reconstruct ``run_id`` strictly from recorded SQLite state and events."""
        if self._persistence is not None:
            return await self._replay_with_persistence(
                self._persistence, run_id=run_id, mode=mode, redact=redact
            )
        assert self._db_path is not None
        async with SQLiteDatabase(self._db_path, read_only=True) as db:
            return await self._replay_with_persistence(
                SQLitePersistence(db), run_id=run_id, mode=mode, redact=redact
            )

    async def _replay_with_persistence(
        self,
        persistence: SQLitePersistence,
        *,
        run_id: str,
        mode: ReplayMode,
        redact: bool,
    ) -> ReplayReport:
        inspector = ExecutionInspector(persistence, extra_secrets=self._extra_secrets)
        try:
            # Load raw inspection without failing immediately on corrupted checkpoint
            # so verifier can report INCONSISTENT cleanly.
            run_record = await persistence.runs.get(run_id)
            if run_record is None:
                return ReplayReport(
                    run_id=run_id,
                    workflow_name="unknown",
                    workflow_version="0.0.0",
                    workflow_hash="0" * 64,
                    mode=mode,
                    verification_status=ReplayVerificationStatus.REPLAY_UNAVAILABLE,
                    events_processed=0,
                    recorded_model_calls=0,
                    recorded_tool_calls=0,
                    live_model_calls=0,
                    live_tool_calls=0,
                    mcp_connections=0,
                    state_matches=False,
                    missing_records=(f"run:{run_id}",),
                    inconsistencies=(f"Run '{run_id}' not found.",),
                )
            wf_ver = await persistence.workflows.get(run_record.context.workflow_version_id)
            if wf_ver is None:
                return ReplayReport(
                    run_id=run_id,
                    workflow_name="unknown",
                    workflow_version="0.0.0",
                    workflow_hash=run_record.context.workflow_hash,
                    mode=mode,
                    verification_status=ReplayVerificationStatus.REPLAY_UNAVAILABLE,
                    events_processed=0,
                    recorded_model_calls=0,
                    recorded_tool_calls=0,
                    live_model_calls=0,
                    live_tool_calls=0,
                    mcp_connections=0,
                    state_matches=False,
                    missing_records=(f"workflow_version:{run_record.context.workflow_version_id}",),
                    inconsistencies=("Workflow version record missing.",),
                )
            workflow = wf_ver.definition

            # Inspect without checkpoint exception aborting before verifier checks.
            # Temporarily bypass verify_consistency inside inspect_run by calling components
            # if checkpoint verification raises PersistenceError.
            try:
                inspection = await inspector.inspect_run(run_id, redact=redact)
            except PersistenceError as exc:
                if exc.code.startswith("CHECKPOINT_"):
                    # Re-assemble inspection without verify_consistency so verifier
                    # reports INCONSISTENT with full context.
                    steps = await persistence.steps.list_for_run(run_id)
                    attempts = await persistence.attempts.list_for_run(run_id)
                    events = await persistence.events.list_events(run_id)
                    from agentruntime.observability.inspection import (
                        DetailedRunInspection,
                        InspectedStep,
                    )

                    deps_by_step = {
                        s.id: tuple(d.step_id for d in s.depends_on) for s in workflow.steps
                    }
                    inspected_steps = tuple(
                        InspectedStep(
                            step_id=s.execution.step_id,
                            step_run_id=s.execution.step_run_id,
                            logical_operation_id=s.execution.logical_operation_id,
                            status=s.execution.status,
                            attempt_count=s.execution.attempt_count,
                            depends_on=deps_by_step.get(s.execution.step_id, ()),
                            output=s.output,
                            error_code=s.execution.error_code,
                            error_message=s.execution.error_message,
                        )
                        for s in steps
                    )
                    inspection = DetailedRunInspection(
                        run_id=run_id,
                        status=run_record.context.status,
                        workflow_version_id=wf_ver.id,
                        workflow_name=workflow.name,
                        workflow_version=workflow.version,
                        workflow_hash=wf_ver.definition_hash,
                        correlation_id=run_record.context.correlation_id,
                        steps=inspected_steps,
                        attempts=tuple(attempts),
                        events=tuple(events),
                        agent_sessions=(),
                        model_calls=(),
                        tool_requests=(),
                        authorization_audits=(),
                        approvals=(),
                        operation_ledger=(),
                        budget=None,
                        trace_segments=(),
                        terminal_error_code=run_record.error_code,
                        terminal_error_message=run_record.error_message,
                    )
                else:
                    raise

            return await verify_and_build_replay_report(
                persistence=persistence,
                inspection=inspection,
                workflow=workflow,
                mode=mode,
            )
        except ReplayError:
            raise
        except Exception as exc:
            raise ReplayError(
                f"Replay failed for run '{run_id}': {exc}",
                code="REPLAY_FAILED",
                details={"run_id": run_id},
            ) from exc
