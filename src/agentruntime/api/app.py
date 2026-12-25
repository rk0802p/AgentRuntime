"""FastAPI local REST API application sharing ``ApplicationService``."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from agentruntime import __version__
from agentruntime.api.auth import ApiAuthError, AuthPrincipal, authenticate_request
from agentruntime.api.errors import error_envelope, map_exception_to_http
from agentruntime.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalSummaryResponse,
    AttemptSummaryResponse,
    AuthMeResponse,
    CancelRunRequest,
    CancelRunResponse,
    DatabaseIntegrityResponse,
    EventItemResponse,
    EventPageResponse,
    HealthResponse,
    ReplayRequest,
    ReplayResponse,
    RunAcceptedResponse,
    RunDetailResponse,
    RunListItemResponse,
    RunSubmitRequest,
    RuntimeStatusResponse,
    StepSummaryResponse,
    ToolInventoryResponse,
    VersionResponse,
    WorkflowDetailResponse,
    WorkflowRegisterRequest,
    WorkflowSummaryResponse,
    WorkflowValidateRequest,
    WorkflowValidateResponse,
)
from agentruntime.application.configuration import ApiConfiguration, ApiRole
from agentruntime.application.service import ApplicationService
from agentruntime.exceptions import AgentRuntimeError, WorkflowValidationError
from agentruntime.models.approval import ApprovalStatus
from agentruntime.models.execution import RunStatus
from agentruntime.models.workflow import WorkflowDefinition
from agentruntime.replay.models import ReplayMode
from agentruntime.security.filesystem import FilesystemGuard


def _request_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    return str(rid) if rid else "req_unknown"


def _approval_to_response(rec: Any) -> ApprovalSummaryResponse:
    req = rec.request
    return ApprovalSummaryResponse(
        approval_id=req.approval_id,
        run_id=req.run_id,
        step_run_id=req.step_run_id,
        step_id=rec.step_id,
        logical_operation_id=req.logical_operation_id,
        tool_name=req.tool_name,
        tool_version=req.tool_version,
        argument_hash=req.argument_hash,
        arguments_redacted={"summary": rec.summary},
        policy_id=rec.policy_id,
        policy_version=req.policy_version,
        status=req.status.value,
        reason=req.reason,
        requested_at=req.requested_at,
        expires_at=req.expires_at,
        decided_at=req.decided_at,
        decided_by=req.decided_by,
        decision_note=req.decision_note,
    )


def _capabilities_for_role(role: ApiRole, *, allow_workflow_registration: bool) -> list[str]:
    caps = ["inspect", "replay", "view_approvals", "view_tools"]
    if role in {ApiRole.EXECUTOR, ApiRole.OPERATOR}:
        caps.extend(["submit_run", "resume_run", "cancel_run"])
    if role is ApiRole.OPERATOR:
        caps.append("decide_approval")
        if allow_workflow_registration:
            caps.append("register_workflow")
    return caps


def create_app(
    service: ApplicationService,
    *,
    api_config: ApiConfiguration | None = None,
    manage_service_lifecycle: bool = True,
    studio_dist_dir: Path | None = None,
) -> FastAPI:
    """Create a FastAPI app backed by a single shared ``ApplicationService``."""
    cfg = api_config if api_config is not None else ApiConfiguration()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if manage_service_lifecycle and not service.is_open:
            await service.open()
        try:
            yield
        finally:
            if manage_service_lifecycle and service.is_open:
                await service.close()

    app = FastAPI(
        title="AgentRuntime Local API",
        version=__version__,
        description=(
            "Local-first durable execution engine REST API. "
            "Requires Bearer token authentication mapped to reader/executor/operator roles. "
            "Designed for local development on loopback (127.0.0.1), not public deployment."
        ),
        lifespan=lifespan,
    )

    if cfg.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cfg.allowed_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Total-Count", "X-Request-ID"],
        )

    @app.middleware("http")
    async def _request_guard_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = request.headers.get("x-request-id") or f"req_{uuid4().hex[:12]}"
        request.state.request_id = req_id

        # Enforce actual body byte limit incrementally (do not buffer unbounded chunked bodies).
        if request.method in {"POST", "PUT", "PATCH"}:
            declared = request.headers.get("content-length")
            if declared is not None:
                try:
                    if int(declared) > cfg.max_request_bytes:
                        return JSONResponse(
                            status_code=413,
                            content=error_envelope(
                                "PAYLOAD_TOO_LARGE",
                                f"Request body exceeds {cfg.max_request_bytes} bytes.",
                                req_id,
                            ),
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content=error_envelope(
                            "INVALID_CONTENT_LENGTH",
                            "Content-Length header must be an integer.",
                            req_id,
                        ),
                    )
            chunks: list[bytes] = []
            total_bytes = 0
            async for chunk in request.stream():
                total_bytes += len(chunk)
                if total_bytes > cfg.max_request_bytes:
                    return JSONResponse(
                        status_code=413,
                        content=error_envelope(
                            "PAYLOAD_TOO_LARGE",
                            f"Request body exceeds {cfg.max_request_bytes} bytes.",
                            req_id,
                        ),
                    )
                chunks.append(chunk)
            # Cache bounded body so downstream FastAPI/Starlette handlers can read it once.
            request._body = b"".join(chunks)

        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(AgentRuntimeError)
    async def _domain_error_handler(request: Request, exc: AgentRuntimeError) -> JSONResponse:
        status, code, message = map_exception_to_http(exc)
        return JSONResponse(
            status_code=status,
            content=error_envelope(code, message, _request_id(request)),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_envelope(
                "REQUEST_VALIDATION_ERROR",
                f"Request validation failed ({len(exc.errors())} error(s)).",
                _request_id(request),
            ),
        )

    @app.exception_handler(Exception)
    async def _unexpected_error_handler(request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content=error_envelope(
                "INTERNAL_ERROR",
                "An unexpected internal error occurred.",
                _request_id(request),
            ),
        )

    def _authenticate(request: Request) -> AuthPrincipal:
        return authenticate_request(
            authorization_header=request.headers.get("authorization"),
            query_params=list(request.query_params.keys()),
            credentials=cfg.credentials,
        )

    def require_role(role: ApiRole) -> Callable[[Request], AuthPrincipal]:
        def _dep(request: Request) -> AuthPrincipal:
            principal = _authenticate(request)
            principal.require_role(role)
            return principal

        return _dep

    require_reader = require_role(ApiRole.READER)
    require_executor = require_role(ApiRole.EXECUTOR)
    require_operator = require_role(ApiRole.OPERATOR)

    # ------------------------------------------------------------------
    # Runtime health & status
    # ------------------------------------------------------------------

    @app.get("/health", response_model=HealthResponse, tags=["runtime"])
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    @app.get("/api/v1/runtime/version", response_model=VersionResponse, tags=["runtime"])
    async def runtime_version() -> VersionResponse:
        return VersionResponse(version=__version__)

    @app.get("/api/v1/auth/me", response_model=AuthMeResponse, tags=["auth"])
    async def auth_me(
        principal: AuthPrincipal = Depends(require_reader),
    ) -> AuthMeResponse:
        """Return server-derived actor identity and capability summary (never tokens)."""
        return AuthMeResponse(
            actor_id=principal.actor_id,
            role=principal.role.value,
            capabilities=_capabilities_for_role(
                principal.role,
                allow_workflow_registration=cfg.allow_workflow_registration,
            ),
        )

    @app.get(
        "/api/v1/runtime/status",
        response_model=RuntimeStatusResponse,
        tags=["runtime"],
    )
    async def runtime_status(
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> RuntimeStatusResponse:
        st = service.get_runtime_status()
        return RuntimeStatusResponse(
            version=st.version,
            database_path=st.database_path,
            database_exists=st.database_exists,
            read_only=st.read_only,
            is_open=st.is_open,
            owns_database=st.owns_database,
            active_execution=st.active_execution,
            max_concurrency=st.max_concurrency,
            policy_id=st.policy_id,
            policy_version=st.policy_version,
            telemetry_enabled=st.telemetry_enabled,
            dependencies={
                "cli": st.dependencies.cli,
                "api": st.dependencies.api,
                "mcp": st.dependencies.mcp,
                "otel": st.dependencies.otel,
            },
        )

    @app.get(
        "/api/v1/runtime/db-check",
        response_model=DatabaseIntegrityResponse,
        tags=["runtime"],
    )
    async def runtime_db_check(
        _principal: AuthPrincipal = Depends(require_operator),
    ) -> DatabaseIntegrityResponse:
        """Run read-only SQLite structural and foreign-key integrity checks (operator only)."""
        report = await service.check_database_integrity()
        return DatabaseIntegrityResponse(
            ok=report.ok,
            integrity_messages=list(report.integrity_messages),
            foreign_key_violations=[
                {
                    "table": table,
                    "rowid": rowid,
                    "parent": parent,
                    "fkid": fkid,
                }
                for table, rowid, parent, fkid in report.foreign_key_violations
            ],
        )

    # ------------------------------------------------------------------
    # Workflows
    # ------------------------------------------------------------------

    @app.get(
        "/api/v1/workflows",
        response_model=list[WorkflowSummaryResponse],
        tags=["workflows"],
    )
    async def list_workflows(
        response: Response,
        search: str | None = Query(default=None, max_length=128),
        limit: int = Query(default=50, ge=1, le=cfg.max_page_size),
        offset: int = Query(default=0, ge=0),
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> list[WorkflowSummaryResponse]:
        total = await service.count_workflows(search=search)
        items = await service.list_workflows(search=search, limit=limit, offset=offset)
        response.headers["X-Total-Count"] = str(total)
        return [
            WorkflowSummaryResponse(
                workflow_version_id=w.workflow_version_id,
                name=w.name,
                version=w.version,
                definition_hash=w.definition_hash,
                step_count=w.step_count,
                created_at=w.created_at,
            )
            for w in items
        ]

    @app.post(
        "/api/v1/workflows/validate",
        response_model=WorkflowValidateResponse,
        tags=["workflows"],
    )
    async def validate_workflow(
        body: WorkflowValidateRequest,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> WorkflowValidateResponse:
        try:
            wf = WorkflowDefinition.model_validate(body.definition)
        except Exception as exc:
            raise WorkflowValidationError(f"Invalid workflow definition: {exc}") from exc
        order = service.validate_workflow(wf, check_registrations=False)
        return WorkflowValidateResponse(
            valid=True,
            name=wf.name,
            version=wf.version,
            definition_hash=wf.definition_hash(),
            topological_order=order,
        )

    @app.post(
        "/api/v1/workflows",
        response_model=WorkflowSummaryResponse,
        status_code=201,
        tags=["workflows"],
    )
    async def register_workflow(
        body: WorkflowRegisterRequest,
        _principal: AuthPrincipal = Depends(require_operator),
    ) -> WorkflowSummaryResponse:
        if not cfg.allow_workflow_registration:
            raise ApiAuthError(
                "Workflow registration via API is disabled by server configuration.",
                status_code=403,
                code="WORKFLOW_REGISTRATION_DISABLED",
            )
        try:
            wf = WorkflowDefinition.model_validate(body.definition)
        except Exception as exc:
            raise WorkflowValidationError(f"Invalid workflow definition: {exc}") from exc
        wfv = await service.register_workflow(wf)
        return WorkflowSummaryResponse(
            workflow_version_id=wfv.id,
            name=wfv.name,
            version=wfv.version,
            definition_hash=wfv.definition_hash,
            step_count=len(wfv.definition.steps),
            created_at=wfv.created_at,
        )

    @app.get(
        "/api/v1/workflows/{workflow_id}",
        response_model=WorkflowDetailResponse,
        tags=["workflows"],
    )
    async def get_workflow(
        workflow_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> WorkflowDetailResponse:
        wfv = await service.get_workflow(workflow_id)
        return WorkflowDetailResponse(
            workflow_version_id=wfv.id,
            name=wfv.name,
            version=wfv.version,
            definition_hash=wfv.definition_hash,
            created_at=wfv.created_at,
            definition=wfv.definition.model_dump(mode="json"),
        )

    # ------------------------------------------------------------------
    # Executions
    # ------------------------------------------------------------------

    @app.post(
        "/api/v1/runs",
        response_model=RunAcceptedResponse,
        status_code=202,
        tags=["runs"],
    )
    async def submit_run(
        body: RunSubmitRequest,
        response: Response,
        principal: AuthPrincipal = Depends(require_executor),
    ) -> RunAcceptedResponse:
        wfv = await service.get_workflow(body.workflow_version_id)
        if cfg.allowed_workflow_names is not None and wfv.name not in cfg.allowed_workflow_names:
            raise ApiAuthError(
                f"Workflow '{wfv.name}' is not allowlisted for API execution.",
                status_code=403,
                code="WORKFLOW_NOT_ALLOWLISTED",
            )
        if body.execute_now:
            result = await service.run(
                wfv.definition,
                inputs=body.inputs,
                idempotency_key=body.idempotency_key,
                idempotency_namespace=principal.namespace,
            )
            response.status_code = 200
            return RunAcceptedResponse(
                run_id=result.run_id,
                status=result.status.value,
                workflow_version_id=wfv.id,
                deduplicated=False,
            )

        accepted = await service.submit_run(
            wfv.definition,
            inputs=body.inputs,
            idempotency_key=body.idempotency_key,
            idempotency_namespace=principal.namespace,
        )
        return RunAcceptedResponse(
            run_id=accepted.run_id,
            status=accepted.status.value,
            workflow_version_id=accepted.workflow_version_id,
            deduplicated=accepted.deduplicated,
        )

    @app.get("/api/v1/runs", response_model=list[RunListItemResponse], tags=["runs"])
    async def list_runs(
        response: Response,
        status: str | None = Query(default=None),
        workflow_name: str | None = Query(default=None, max_length=128),
        limit: int = Query(default=50, ge=1, le=cfg.max_page_size),
        offset: int = Query(default=0, ge=0),
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> list[RunListItemResponse]:
        status_enum: RunStatus | None = None
        if status is not None:
            try:
                status_enum = RunStatus(status)
            except ValueError as exc:
                raise AgentRuntimeError(
                    f"Unknown run status filter '{status}'.",
                    code="INVALID_STATUS_FILTER",
                ) from exc
        total = await service.count_runs(status=status_enum, workflow_name=workflow_name)
        items = await service.list_runs(
            status=status_enum,
            workflow_name=workflow_name,
            limit=limit,
            offset=offset,
        )
        response.headers["X-Total-Count"] = str(total)
        return [
            RunListItemResponse(
                run_id=r.run_id,
                workflow_version_id=r.workflow_version_id,
                workflow_name=r.workflow_name,
                workflow_version=r.workflow_version,
                workflow_hash=r.workflow_hash,
                status=r.status.value,
                created_at=r.created_at,
                updated_at=r.updated_at,
                started_at=r.started_at,
                finished_at=r.finished_at,
                error_code=r.error_code,
            )
            for r in items
        ]

    @app.get("/api/v1/runs/{run_id}", response_model=RunDetailResponse, tags=["runs"])
    async def get_run(
        run_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> RunDetailResponse:
        ins = await service.inspect_run(run_id, redact=True)
        return RunDetailResponse(
            run_id=ins.run_id,
            status=ins.status.value,
            workflow_version_id=ins.workflow_version_id,
            workflow_name=ins.workflow_name,
            workflow_version=ins.workflow_version,
            workflow_hash=ins.workflow_hash,
            correlation_id=ins.correlation_id,
            steps=[
                StepSummaryResponse(
                    step_id=s.step_id,
                    step_run_id=s.step_run_id,
                    logical_operation_id=s.logical_operation_id,
                    status=s.status.value,
                    attempt_count=s.attempt_count,
                    depends_on=list(s.depends_on),
                    output=s.output,
                    error_code=s.error_code,
                    error_message=s.error_message,
                )
                for s in ins.steps
            ],
            attempt_count=len(ins.attempts),
            event_count=len(ins.events),
            terminal_error_code=ins.terminal_error_code,
            terminal_error_message=ins.terminal_error_message,
        )

    @app.get(
        "/api/v1/runs/{run_id}/steps",
        response_model=list[StepSummaryResponse],
        tags=["runs"],
    )
    async def get_run_steps(
        run_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> list[StepSummaryResponse]:
        ins = await service.inspect_run(run_id, redact=True)
        return [
            StepSummaryResponse(
                step_id=s.step_id,
                step_run_id=s.step_run_id,
                logical_operation_id=s.logical_operation_id,
                status=s.status.value,
                attempt_count=s.attempt_count,
                depends_on=list(s.depends_on),
                output=s.output,
                error_code=s.error_code,
                error_message=s.error_message,
            )
            for s in ins.steps
        ]

    @app.get(
        "/api/v1/runs/{run_id}/attempts",
        response_model=list[AttemptSummaryResponse],
        tags=["runs"],
    )
    async def get_run_attempts(
        run_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> list[AttemptSummaryResponse]:
        attempts = await service.list_attempts(run_id)
        return [
            AttemptSummaryResponse(
                attempt_id=a.attempt_id,
                step_run_id=a.step_run_id,
                step_id=a.step_id,
                logical_operation_id=a.logical_operation_id,
                attempt_number=a.attempt_number,
                status=a.status.value,
                started_at=a.started_at,
                finished_at=a.finished_at,
                error_code=a.error_code,
                error_message=a.error_message,
            )
            for a in attempts
        ]

    @app.post(
        "/api/v1/runs/{run_id}/resume",
        response_model=RunAcceptedResponse,
        tags=["runs"],
    )
    async def resume_run(
        run_id: str,
        _principal: AuthPrincipal = Depends(require_executor),
    ) -> RunAcceptedResponse:
        ins = await service.inspect_run(run_id, redact=True)
        res = await service.resume_run(run_id)
        return RunAcceptedResponse(
            run_id=res.run_id,
            status=res.status.value,
            workflow_version_id=ins.workflow_version_id,
            deduplicated=False,
        )

    @app.post(
        "/api/v1/runs/{run_id}/cancel",
        response_model=CancelRunResponse,
        tags=["runs"],
    )
    async def cancel_run(
        run_id: str,
        body: CancelRunRequest,
        _principal: AuthPrincipal = Depends(require_executor),
    ) -> CancelRunResponse:
        await service.cancel_run(run_id, reason=body.reason)
        return CancelRunResponse(
            run_id=run_id,
            cancellation_requested=True,
            reason=body.reason,
        )

    # ------------------------------------------------------------------
    # Inspection, Metrics & Replay
    # ------------------------------------------------------------------

    @app.get(
        "/api/v1/runs/{run_id}/events",
        response_model=EventPageResponse,
        tags=["observability"],
    )
    async def list_run_events(
        run_id: str,
        from_sequence: int | None = Query(default=None, ge=0),
        to_sequence: int | None = Query(default=None, ge=0),
        step_id: str | None = Query(default=None, max_length=128),
        event_type: str | None = Query(default=None, max_length=128),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=cfg.max_page_size),
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> EventPageResponse:
        page = await service.list_events(
            run_id,
            from_sequence=from_sequence,
            to_sequence=to_sequence,
            step_id=step_id,
            event_type=event_type,
            offset=offset,
            limit=limit,
        )
        return EventPageResponse(
            run_id=page.run_id,
            total_matching=page.total_matching,
            offset=page.offset,
            limit=page.limit,
            events=[
                EventItemResponse(
                    event_id=ev.event_id,
                    sequence=ev.sequence,
                    event_type=ev.event_type.value,
                    step_id=ev.step_id,
                    attempt_id=ev.attempt_id,
                    timestamp=ev.timestamp,
                    payload=dict(ev.payload),
                )
                for ev in page.events
            ],
        )

    @app.get("/api/v1/runs/{run_id}/trace", tags=["observability"])
    async def get_run_trace(
        run_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> dict[str, Any]:
        return await service.get_run_trace(run_id)

    @app.get("/api/v1/runs/{run_id}/spans", tags=["observability"])
    async def list_run_spans(
        run_id: str,
        response: Response,
        step_id: str | None = Query(default=None, max_length=128),
        name: str | None = Query(default=None, max_length=128),
        status: str | None = Query(default=None, max_length=64),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=cfg.max_page_size),
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> dict[str, Any]:
        payload = await service.list_run_spans(
            run_id,
            step_id=step_id,
            name=name,
            status=status,
            offset=offset,
            limit=limit,
        )
        response.headers["X-Total-Count"] = str(payload["total_matching"])
        return payload

    @app.get("/api/v1/runs/{run_id}/metrics", tags=["observability"])
    async def get_run_metrics(
        run_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> dict[str, Any]:
        return await service.get_run_metrics(run_id)

    @app.post(
        "/api/v1/runs/{run_id}/replay",
        response_model=ReplayResponse,
        tags=["observability"],
    )
    async def replay_run(
        run_id: str,
        body: ReplayRequest | None = None,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> ReplayResponse:
        mode = ReplayMode(body.mode) if body is not None else ReplayMode.FULL_RECORDED
        report = await service.replay_run(run_id, mode=mode)
        return ReplayResponse(
            run_id=report.run_id,
            workflow_name=report.workflow_name,
            workflow_version=report.workflow_version,
            mode=report.mode.value,
            verification_status=report.verification_status.value,
            events_processed=report.events_processed,
            recorded_model_calls=report.recorded_model_calls,
            recorded_tool_calls=report.recorded_tool_calls,
            live_model_calls=report.live_model_calls,
            live_tool_calls=report.live_tool_calls,
            mcp_connections=report.mcp_connections,
            state_matches=report.state_matches,
            missing_records=list(report.missing_records),
            inconsistencies=list(report.inconsistencies),
        )

    @app.get("/api/v1/metrics", tags=["observability"])
    async def global_metrics(
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(await service.get_persisted_metrics())

    # ------------------------------------------------------------------
    # Approvals (Operator-only for decisions)
    # ------------------------------------------------------------------

    @app.get(
        "/api/v1/approvals",
        response_model=list[ApprovalSummaryResponse],
        tags=["approvals"],
    )
    async def list_approvals(
        response: Response,
        run_id: str | None = Query(default=None, max_length=128),
        status: str | None = Query(default="requested"),
        limit: int = Query(default=100, ge=1, le=cfg.max_page_size),
        offset: int = Query(default=0, ge=0),
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> list[ApprovalSummaryResponse]:
        if status is None or status == "requested":
            total = await service.count_approvals(run_id=run_id, status=ApprovalStatus.REQUESTED)
            items = await service.list_pending_approvals(run_id=run_id)
            response.headers["X-Total-Count"] = str(total)
            return [_approval_to_response(rec) for rec in items[offset : offset + limit]]
        status_enum: ApprovalStatus | None = None
        if status != "all":
            try:
                status_enum = ApprovalStatus(status)
            except ValueError as exc:
                raise AgentRuntimeError(
                    f"Unknown approval status filter '{status}'.",
                    code="INVALID_APPROVAL_STATUS_FILTER",
                ) from exc
        total = await service.count_approvals(run_id=run_id, status=status_enum)
        items = await service.list_approvals(
            run_id=run_id,
            status=status_enum,
            limit=limit,
            offset=offset,
        )
        response.headers["X-Total-Count"] = str(total)
        return [_approval_to_response(rec) for rec in items]

    @app.get(
        "/api/v1/approvals/{approval_id}",
        response_model=ApprovalSummaryResponse,
        tags=["approvals"],
    )
    async def get_approval(
        approval_id: str,
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> ApprovalSummaryResponse:
        rec = await service.get_approval(approval_id)
        return _approval_to_response(rec)

    @app.post(
        "/api/v1/approvals/{approval_id}/decision",
        response_model=ApprovalSummaryResponse,
        tags=["approvals"],
    )
    async def decide_approval(
        approval_id: str,
        body: ApprovalDecisionRequest,
        principal: AuthPrincipal = Depends(require_operator),
    ) -> ApprovalSummaryResponse:
        # Actor identity is ALWAYS derived from the verified server-side credential.
        if body.decision == "approve":
            rec = await service.approve_request(
                approval_id, decided_by=principal.actor_id, note=body.note
            )
        else:
            rec = await service.reject_request(
                approval_id, decided_by=principal.actor_id, note=body.note
            )
        return _approval_to_response(rec)

    # ------------------------------------------------------------------
    # Tool inventory (redacted metadata only)
    # ------------------------------------------------------------------

    @app.get(
        "/api/v1/tools",
        response_model=list[ToolInventoryResponse],
        tags=["tools"],
    )
    async def list_tools(
        _principal: AuthPrincipal = Depends(require_reader),
    ) -> list[ToolInventoryResponse]:
        return [
            ToolInventoryResponse(
                name=t.name,
                kind=t.kind,
                version=t.version,
                side_effect_category=t.side_effect_category,
                requires_approval=t.requires_approval,
                description=t.description,
            )
            for t in service.list_tools()
        ]

    if studio_dist_dir is not None:
        resolved_root = studio_dist_dir.resolve()
        index_html = resolved_root / "index.html"
        if not resolved_root.is_dir() or not index_html.is_file():
            raise ValueError(
                f"studio_dist_dir '{studio_dist_dir}' must be a directory containing index.html."
            )
        static_guard = FilesystemGuard((str(resolved_root),), allow_write=False)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_studio(full_path: str, request: Request) -> Response:
            # Never shadow unknown API paths with the SPA HTML shell.
            if full_path == "api" or full_path.startswith("api/"):
                return JSONResponse(
                    status_code=404,
                    content=error_envelope(
                        code="NOT_FOUND",
                        message="API endpoint not found.",
                        request_id=_request_id(request),
                    ),
                )
            if not full_path:
                return FileResponse(index_html)
            try:
                candidate = static_guard.resolve_and_validate(
                    str(resolved_root / full_path),
                    for_write=False,
                )
            except Exception:
                return JSONResponse(
                    status_code=404,
                    content=error_envelope(
                        code="NOT_FOUND",
                        message="Static asset not found.",
                        request_id=_request_id(request),
                    ),
                )
            if candidate.is_file():
                return FileResponse(candidate)
            # Only extensionless paths fall back to SPA index.html.
            if "." not in Path(full_path).name:
                return FileResponse(index_html)
            return JSONResponse(
                status_code=404,
                content=error_envelope(
                    code="NOT_FOUND",
                    message="Static asset not found.",
                    request_id=_request_id(request),
                ),
            )

    return app
