import { useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  Activity,
  ArrowLeft,
  Ban,
  GitBranch,
  History,
  Play,
  RotateCcw,
  ShieldAlert,
} from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useAuth } from "@/features/auth/AuthContext";
import {
  useCancelRunMutation,
  useResumeRunMutation,
  useRunAttemptsQuery,
  useRunDetailQuery,
  useRunEventsQuery,
  useRunTraceQuery,
  useWorkflowDetailQuery,
} from "@/lib/query/hooks";
import { isAmbiguousMutationError, StudioApiError } from "@/lib/api/errors";
import { getRunActionAvailability } from "@/lib/operations/actionPolicy";
import { getRunStatusMeta } from "@/lib/formatting/format";
import { Button } from "@/components/ui/Button";
import { CodeId } from "@/components/ui/CodeId";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { EmptyState, ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { WorkflowDagCanvas } from "@/features/workflows/graph/WorkflowDagCanvas";
import { StepInspectorPanel } from "@/features/runs/inspector/StepInspectorPanel";
import { EventTimelinePanel } from "@/features/events/EventTimelinePanel";
import { TraceExplorerPanel } from "@/features/traces/TraceExplorerPanel";
import { ReplayPanel } from "@/features/replay/ReplayPanel";
import type { EventItemResponse } from "@/types/api";

type InspectorTab = "execution" | "events" | "traces" | "replay";

function parseTab(raw: string | null): InspectorTab {
  if (raw === "events" || raw === "traces" || raw === "replay") {
    return raw;
  }
  return "execution";
}

function RunInspectorContent() {
  const { runId = "" } = useParams<{ runId: string }>();
  const { hasCapability, sessionId } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();

  const activeTab = parseTab(searchParams.get("tab"));
  const selectedStepId = searchParams.get("step");
  const selectedAttemptId = searchParams.get("attempt");

  const [highlightedStepId, setHighlightedStepId] = useState<string | null>(null);
  const [eventStepFilter, setEventStepFilter] = useState("");
  const [eventTypePrefix, setEventTypePrefix] = useState("");
  const [eventOffset, setEventOffset] = useState(0);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelReason, setCancelReason] = useState("Cancellation requested via Studio.");
  const [opFeedback, setOpFeedback] = useState<{
    tone: "success" | "warning" | "danger" | "info";
    title: string;
    message: string;
  } | null>(null);
  const eventLimit = 50;

  const resumeMutation = useResumeRunMutation();
  const cancelMutation = useCancelRunMutation();

  const runQuery = useRunDetailQuery(runId, true);
  const run = runQuery.data;
  const runStatusMeta = run ? getRunStatusMeta(run.status) : null;
  const isActive = runStatusMeta?.isActive ?? false;

  // Pin strictly to the exact historical workflow_version_id recorded on the run.
  // Never substitute the latest version of the workflow name.
  const workflowQuery = useWorkflowDetailQuery(run?.workflow_version_id);
  const attemptsQuery = useRunAttemptsQuery(runId, isActive);
  const traceQuery = useRunTraceQuery(activeTab === "traces" || run ? runId : null);
  const eventsQuery = useRunEventsQuery(
    runId,
    {
      stepId: eventStepFilter || null,
      eventType: eventTypePrefix || null,
      offset: eventOffset,
      limit: eventLimit,
    },
    isActive,
  );

  const hashMismatch =
    Boolean(run && workflowQuery.data) &&
    run?.workflow_hash !== workflowQuery.data?.definition_hash;

  const knownStepIds = useMemo(() => {
    const ids = new Set<string>();
    for (const s of run?.steps ?? []) ids.add(s.step_id);
    for (const s of workflowQuery.data?.definition.steps ?? []) ids.add(s.id);
    return Array.from(ids);
  }, [run?.steps, workflowQuery.data?.definition.steps]);

  const selectedStepDef = useMemo(() => {
    if (!selectedStepId || !workflowQuery.data) return null;
    return workflowQuery.data.definition.steps.find((s) => s.id === selectedStepId) ?? null;
  }, [selectedStepId, workflowQuery.data]);

  const selectedRuntimeStep = useMemo(() => {
    if (!selectedStepId || !run) return null;
    return run.steps.find((s) => s.step_id === selectedStepId) ?? null;
  }, [run, selectedStepId]);

  const retriedStepsCount = useMemo(
    () => (run?.steps ?? []).filter((s) => s.attempt_count > 1).length,
    [run?.steps],
  );
  const unknownOutcomeCount = useMemo(
    () => (run?.steps ?? []).filter((s) => s.status === "unknown_outcome").length,
    [run?.steps],
  );
  const failedStepsCount = useMemo(
    () => (run?.steps ?? []).filter((s) => s.status === "failed").length,
    [run?.steps],
  );
  const retainedEventCount = useMemo(
    () =>
      (eventsQuery.data?.events ?? []).filter((ev) => ev.event_type === "recovery.step_retained")
        .length,
    [eventsQuery.data?.events],
  );

  function updateParams(patch: Record<string, string | null>) {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === "") {
        next.delete(k);
      } else {
        next.set(k, v);
      }
    }
    setSearchParams(next, { replace: true });
  }

  function handleSelectStep(stepId: string | null) {
    setHighlightedStepId(null);
    updateParams({ step: stepId, attempt: null });
  }

  function handleSelectEvent(ev: EventItemResponse) {
    if (ev.step_id) {
      setHighlightedStepId(ev.step_id);
      updateParams({
        tab: "execution",
        step: ev.step_id,
        attempt: ev.attempt_id ?? null,
      });
    }
  }

  function handleFilterEventsByStep(stepId: string) {
    setEventStepFilter(stepId);
    setEventOffset(0);
    updateParams({ tab: "events", step: stepId });
  }

  const actions = run ? getRunActionAvailability(run.status, hasCapability) : null;

  async function handleResume() {
    if (!run || resumeMutation.isPending) return;
    setOpFeedback(null);
    try {
      const { result } = await resumeMutation.mutateAsync(run.run_id);
      setOpFeedback({
        tone: result.status === "succeeded" ? "success" : "info",
        title: `Run transition acknowledged: ${result.status}`,
        message: "Execution state refreshed from authoritative SQLite records.",
      });
    } catch (err) {
      if (isAmbiguousMutationError(err)) {
        setOpFeedback({
          tone: "warning",
          title: "Resume outcome unknown",
          message:
            "The request timed out or lost connection. Aborting a browser fetch does not cancel server work — refreshing persisted run state before retrying.",
        });
      } else if (err instanceof StudioApiError && err.kind === "conflict") {
        setOpFeedback({
          tone: "warning",
          title: "Execution conflict",
          message: `${err.message} (${err.code}).`,
        });
      } else if (err instanceof StudioApiError && err.kind === "forbidden") {
        setOpFeedback({
          tone: "danger",
          title: "Permission denied (403)",
          message: err.message,
        });
      } else {
        setOpFeedback({
          tone: "danger",
          title: "Unable to resume run",
          message: err instanceof StudioApiError ? err.message : "Resume request failed.",
        });
      }
      void runQuery.refetch();
    }
  }

  async function handleConfirmCancel() {
    if (!run || cancelMutation.isPending) return;
    setOpFeedback(null);
    try {
      await cancelMutation.mutateAsync({
        runId: run.run_id,
        body: { reason: cancelReason.trim() || "Cancellation requested via Studio." },
      });
      setCancelOpen(false);
      setOpFeedback({
        tone: "info",
        title: "Cancellation requested",
        message:
          "The backend durably recorded a cooperative cancellation request. The UI reflects the actual persisted status once the scheduler observes it (cancellation is not rollback).",
      });
    } catch (err) {
      setCancelOpen(false);
      if (isAmbiguousMutationError(err)) {
        setOpFeedback({
          tone: "warning",
          title: "Cancellation request outcome unknown",
          message:
            "The network response was lost. Refreshing authoritative run state before offering another request.",
        });
      } else {
        setOpFeedback({
          tone: "danger",
          title: "Cancellation request rejected",
          message: err instanceof StudioApiError ? err.message : "Cancel request failed.",
        });
      }
      void runQuery.refetch();
    }
  }

  if (runQuery.isLoading) {
    return <LoadingSkeleton rows={8} />;
  }

  if (runQuery.isError || !run || !runStatusMeta) {
    const err = runQuery.error;
    return (
      <div className="space-y-4">
        <Link
          to="/runs"
          className="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to Runs
        </Link>
        <ErrorState
          title="Unable to load run inspection"
          message={err instanceof StudioApiError ? err.message : "Run detail request failed."}
          code={err instanceof StudioApiError ? err.code : undefined}
          requestId={err instanceof StudioApiError ? err.requestId : undefined}
          onRetry={() => void runQuery.refetch()}
        />
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="space-y-2">
        <Link
          to="/runs"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Runs
        </Link>

        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2.5">
              <h2 className="text-lg font-semibold text-[var(--text-primary)]">
                {run.workflow_name}
              </h2>
              <span className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-xs text-[var(--text-secondary)]">
                v{run.workflow_version}
              </span>
              <StatusBadge label={runStatusMeta.label} tone={runStatusMeta.tone} />
            </div>
            <div className="flex flex-wrap items-center gap-3 text-xs text-[var(--text-secondary)]">
              <span className="inline-flex items-center gap-1">
                <span className="text-[var(--text-muted)]">Run</span>
                <CodeId value={run.run_id} label="run ID" />
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="text-[var(--text-muted)]">Workflow Hash</span>
                <CodeId value={run.workflow_hash} head={8} tail={4} label="workflow hash" />
              </span>
              <Link
                to={`/workflows/${encodeURIComponent(run.workflow_version_id)}`}
                className="text-[var(--accent)] hover:underline"
              >
                Open pinned definition
              </Link>
            </div>
          </div>

          <dl className="flex flex-wrap gap-4 rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-2 text-xs">
            <div>
              <dt className="text-[var(--text-muted)]">Steps</dt>
              <dd className="font-mono font-semibold text-[var(--text-primary)]">
                {run.steps.length}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Attempts</dt>
              <dd className="font-mono font-semibold text-[var(--text-primary)]">
                {run.attempt_count}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Events</dt>
              <dd className="font-mono font-semibold text-[var(--text-primary)]">
                {run.event_count}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Trace segs</dt>
              <dd className="font-mono font-semibold text-[var(--text-primary)]">
                {traceQuery.data?.trace_segments.length ?? 0}
              </dd>
            </div>
          </dl>
        </div>

        {/* Operational controls toolbar (capability- & state-aware; backend remains authoritative) */}
        <div
          aria-label="Run operational controls"
          className="flex flex-wrap items-center gap-2 pt-1"
        >
          <Button
            size="sm"
            variant="primary"
            disabled={!actions?.canResume || resumeMutation.isPending}
            title={actions?.resumeDisabledReason ?? undefined}
            onClick={() => void handleResume()}
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            {resumeMutation.isPending ? "Executing…" : (actions?.resumeLabel ?? "Resume")}
          </Button>

          <Button
            size="sm"
            variant="danger"
            disabled={!actions?.canCancel || cancelMutation.isPending}
            title={actions?.cancelDisabledReason ?? undefined}
            onClick={() => setCancelOpen(true)}
          >
            <Ban className="h-3.5 w-3.5" aria-hidden="true" />
            {cancelMutation.isPending ? "Requesting…" : "Request Cancel"}
          </Button>

          <Button size="sm" variant="secondary" onClick={() => updateParams({ tab: "replay" })}>
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            Replay Verify
          </Button>

          {run.status === "waiting_approval" ? (
            <Link
              to={`/approvals?run_id=${encodeURIComponent(run.run_id)}&status=requested`}
              className="inline-flex h-8 items-center gap-1.5 rounded-[var(--radius-sm)] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-2.5 text-xs font-medium text-[var(--status-warning-fg)] hover:opacity-90"
            >
              <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />
              Review Pending Approval
            </Link>
          ) : null}
        </div>
      </div>

      {opFeedback ? (
        <Notice tone={opFeedback.tone} title={opFeedback.title}>
          {opFeedback.message}
        </Notice>
      ) : null}

      {/* Contextual reliability notices derived strictly from backend state */}
      {run.status === "waiting_approval" ? (
        <Notice tone="warning" title="Run paused awaiting human approval">
          <span className="inline-flex flex-wrap items-center gap-1.5">
            <ShieldAlert className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>
              Review and decide this request in the{" "}
              <Link
                to={`/approvals?run_id=${encodeURIComponent(run.run_id)}&status=requested`}
                className="font-medium underline"
              >
                Approval Inbox
              </Link>
              . Approval does not auto-resume; click Start/Resume afterward.
            </span>
          </span>
        </Notice>
      ) : null}

      {run.status === "waiting_reconciliation" || unknownOutcomeCount > 0 ? (
        <Notice tone="warning" title="Reconciliation required — unknown external outcome">
          {unknownOutcomeCount} step(s) have an ambiguous external outcome. Studio displays this
          distinctly from ordinary failures so operators do not assume a safe blind retry.
        </Notice>
      ) : null}

      {run.terminal_error_code || run.terminal_error_message ? (
        <div
          role="alert"
          className="rounded-[var(--radius-md)] border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3.5 py-2.5 text-xs text-[var(--status-danger-fg)]"
        >
          <span className="font-mono font-semibold">{run.terminal_error_code ?? "RUN_ERROR"}</span>
          {run.terminal_error_message ? ` — ${run.terminal_error_message}` : ""}
        </div>
      ) : null}

      {(retriedStepsCount > 0 || failedStepsCount > 0 || retainedEventCount > 0) && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {retriedStepsCount > 0 ? (
            <span className="rounded-full border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-2.5 py-0.5 text-[var(--status-warning-fg)]">
              {retriedStepsCount} step{retriedStepsCount === 1 ? "" : "s"} with multiple attempts
            </span>
          ) : null}
          {failedStepsCount > 0 ? (
            <span className="rounded-full border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-2.5 py-0.5 text-[var(--status-danger-fg)]">
              {failedStepsCount} failed step{failedStepsCount === 1 ? "" : "s"}
            </span>
          ) : null}
          {retainedEventCount > 0 ? (
            <span className="rounded-full border border-[var(--status-reconcile-border)] bg-[var(--status-reconcile-bg)] px-2.5 py-0.5 text-[var(--status-reconcile-fg)]">
              {retainedEventCount} recovery-retained step event
              {retainedEventCount === 1 ? "" : "s"} (loaded page)
            </span>
          ) : null}
        </div>
      )}

      {/* Workspace tabs */}
      <div
        role="tablist"
        aria-label="Run inspection views"
        className="flex flex-wrap gap-1 border-b border-[var(--border-subtle)]"
      >
        {(
          [
            { id: "execution", label: "Execution Graph", icon: GitBranch },
            { id: "events", label: `Events (${run.event_count})`, icon: History },
            {
              id: "traces",
              label: `Traces (${traceQuery.data?.trace_segments.length ?? 0})`,
              icon: Activity,
            },
            { id: "replay", label: "Replay Verify", icon: RotateCcw },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon;
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => updateParams({ tab: tab.id })}
              className={`inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                active
                  ? "border-[var(--accent)] text-[var(--accent)]"
                  : "border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              }`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* Tab panels */}
      {activeTab === "execution" ? (
        <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_380px]">
          <div>
            {workflowQuery.isLoading ? (
              <LoadingSkeleton rows={6} />
            ) : workflowQuery.isError || !workflowQuery.data ? (
              <EmptyState
                title="Historical workflow definition unavailable"
                description={`Unable to retrieve pinned workflow version '${run.workflow_version_id}'. The graph view is disabled rather than substituting a newer workflow definition.`}
              />
            ) : hashMismatch ? (
              <EmptyState
                title="Workflow definition hash mismatch"
                description="The retrieved workflow definition hash does not match the hash persisted on this run. Graph rendering is disabled to avoid displaying an inaccurate topology."
              />
            ) : (
              <WorkflowDagCanvas
                definition={workflowQuery.data.definition}
                runtimeSteps={run.steps}
                selectedStepId={selectedStepId}
                highlightedStepId={highlightedStepId}
                onSelectStep={handleSelectStep}
                heightClass="h-[460px]"
              />
            )}
          </div>

          <aside
            aria-label="Step execution inspector"
            className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
          >
            <StepInspectorPanel
              stepDef={selectedStepDef}
              runtimeStep={selectedRuntimeStep}
              attempts={attemptsQuery.data ?? []}
              selectedAttemptId={selectedAttemptId}
              onSelectAttempt={(id) => updateParams({ attempt: id })}
              onFilterEventsByStep={handleFilterEventsByStep}
            />
          </aside>
        </div>
      ) : activeTab === "events" ? (
        <EventTimelinePanel
          page={eventsQuery.data}
          isLoading={eventsQuery.isLoading}
          isError={eventsQuery.isError}
          error={eventsQuery.error}
          stepFilter={eventStepFilter}
          eventTypePrefix={eventTypePrefix}
          offset={eventOffset}
          limit={eventLimit}
          knownStepIds={knownStepIds}
          selectedStepId={selectedStepId}
          onChangeStepFilter={setEventStepFilter}
          onChangeEventTypePrefix={setEventTypePrefix}
          onChangeOffset={setEventOffset}
          onSelectEvent={handleSelectEvent}
          onRetry={() => void eventsQuery.refetch()}
        />
      ) : activeTab === "traces" ? (
        <TraceExplorerPanel
          key={`${sessionId}:${runId}`}
          trace={traceQuery.data}
          isLoading={traceQuery.isLoading}
          onSelectStep={(stepId) => {
            setHighlightedStepId(stepId);
            updateParams({ tab: "execution", step: stepId });
          }}
        />
      ) : (
        <ReplayPanel runId={run.run_id} />
      )}

      <ConfirmDialog
        open={cancelOpen}
        title="Request Cooperative Cancellation"
        description="Cancellation sends a durable request to the runtime. Running Python handlers may not stop instantaneously, external side effects may already have occurred, and cancellation is NOT a rollback."
        confirmLabel="Request Cancel"
        variant="danger"
        isPending={cancelMutation.isPending}
        onConfirm={() => void handleConfirmCancel()}
        onCancel={() => setCancelOpen(false)}
      >
        <div>
          <label
            htmlFor="cancel-run-reason"
            className="block text-xs font-medium text-[var(--text-secondary)]"
          >
            Reason
          </label>
          <input
            id="cancel-run-reason"
            type="text"
            maxLength={512}
            value={cancelReason}
            onChange={(e) => setCancelReason(e.target.value)}
            className="mt-1 h-8 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)]"
          />
        </div>
      </ConfirmDialog>
    </div>
  );
}

export function RunInspectorPage() {
  return (
    <RequireSession>
      <RunInspectorContent />
    </RequireSession>
  );
}
