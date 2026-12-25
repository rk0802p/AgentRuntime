import { AlertTriangle, RotateCw, ShieldAlert } from "lucide-react";
import type {
  AttemptSummaryResponse,
  StepDefinitionSchema,
  StepSummaryResponse,
} from "@/types/api";
import { formatDuration, formatTimestamp, getStepStatusMeta } from "@/lib/formatting/format";
import { CodeId } from "@/components/ui/CodeId";
import { SafeJsonInspector } from "@/components/ui/SafeJsonInspector";
import { EmptyState, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { getStepHandlerLabel } from "@/features/workflows/graph/workflowGraph";

interface StepInspectorPanelProps {
  stepDef: StepDefinitionSchema | null;
  runtimeStep: StepSummaryResponse | null;
  attempts: AttemptSummaryResponse[];
  selectedAttemptId: string | null;
  onSelectAttempt: (attemptId: string | null) => void;
  onFilterEventsByStep?: (stepId: string) => void;
}

function classifyAttemptLabel(
  attempt: AttemptSummaryResponse,
  index: number,
  allAttempts: AttemptSummaryResponse[],
): { label: string; tone: "neutral" | "warning" | "reconcile" | "success" | "danger" } {
  if (attempt.status === "unknown_outcome") {
    return { label: "Ambiguous outcome", tone: "reconcile" };
  }
  if (attempt.error_code?.toLowerCase().includes("interrupt")) {
    return { label: "Interrupted", tone: "warning" };
  }
  if (index === 0) {
    return { label: "Initial attempt", tone: "neutral" };
  }
  const prev = allAttempts[index - 1];
  if (prev?.error_code?.toLowerCase().includes("interrupt")) {
    return { label: "Recovery re-execution", tone: "reconcile" };
  }
  if (attempt.status === "succeeded") {
    return { label: "Retry succeeded", tone: "success" };
  }
  return { label: `Retry #${attempt.attempt_number}`, tone: "warning" };
}

export function StepInspectorPanel({
  stepDef,
  runtimeStep,
  attempts,
  selectedAttemptId,
  onSelectAttempt,
  onFilterEventsByStep,
}: StepInspectorPanelProps) {
  if (!stepDef && !runtimeStep) {
    return (
      <EmptyState
        title="Select a step to inspect"
        description="Click a node in the workflow graph or choose a step chip below the canvas to view its persisted state, configuration, and attempt history."
      />
    );
  }

  const stepId = runtimeStep?.step_id ?? stepDef?.id ?? "";
  const statusMeta = runtimeStep ? getStepStatusMeta(runtimeStep.status) : null;
  const stepAttempts = [...attempts]
    .filter((a) => a.step_id === stepId)
    .sort((a, b) => a.attempt_number - b.attempt_number);

  return (
    <div className="space-y-4 text-xs">
      <div className="space-y-1.5 border-b border-[var(--border-subtle)] pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-mono text-sm font-semibold text-[var(--text-primary)]">{stepId}</h3>
          {statusMeta ? <StatusBadge label={statusMeta.label} tone={statusMeta.tone} /> : null}
        </div>
        {stepDef ? (
          <p className="text-[var(--text-secondary)]">
            <span className="mr-1.5 rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[10px] uppercase">
              {stepDef.type}
            </span>
            {getStepHandlerLabel(stepDef)}
          </p>
        ) : (
          <p className="italic text-[var(--text-muted)]">
            Declared definition unavailable for this step.
          </p>
        )}
      </div>

      {runtimeStep?.status === "waiting_approval" ? (
        <Notice tone="warning" title="Waiting for human approval">
          <span className="inline-flex items-center gap-1">
            <ShieldAlert className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            Review and decide this pending request on the Approvals page (operator role required).
          </span>
        </Notice>
      ) : null}

      {runtimeStep?.status === "skipped" ? (
        <Notice tone="info" title="Step skipped">
          Inspect step events to distinguish an intentionally unselected conditional branch from a
          step blocked by a failed, cancelled, or unknown-outcome dependency.
        </Notice>
      ) : null}

      {runtimeStep?.status === "unknown_outcome" ? (
        <Notice tone="warning" title="Unknown external outcome — reconciliation required">
          This is <strong>not</strong> a confirmed failure. The runtime recorded an ambiguous
          external side effect and will not blindly retry it.
        </Notice>
      ) : null}

      {runtimeStep ? (
        <dl className="grid grid-cols-2 gap-2.5">
          <div>
            <dt className="text-[var(--text-muted)]">Attempts</dt>
            <dd className="mt-0.5 font-mono font-semibold text-[var(--text-primary)]">
              {runtimeStep.attempt_count}
            </dd>
          </div>
          <div>
            <dt className="text-[var(--text-muted)]">Step Run ID</dt>
            <dd className="mt-0.5">
              <CodeId value={runtimeStep.step_run_id} head={6} tail={4} label="step run ID" />
            </dd>
          </div>
          <div className="col-span-2">
            <dt className="text-[var(--text-muted)]">Logical Operation ID</dt>
            <dd className="mt-0.5">
              <CodeId
                value={runtimeStep.logical_operation_id}
                head={10}
                tail={6}
                label="logical operation ID"
              />
            </dd>
          </div>
        </dl>
      ) : (
        <p className="italic text-[var(--text-muted)]">No persisted step execution record yet.</p>
      )}

      {runtimeStep?.error_code || runtimeStep?.error_message ? (
        <div
          role="alert"
          className="rounded-[var(--radius-md)] border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] p-3 text-[var(--status-danger-fg)]"
        >
          <div className="flex items-center gap-1.5 font-medium">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span className="font-mono">{runtimeStep.error_code ?? "STEP_ERROR"}</span>
          </div>
          {runtimeStep.error_message ? (
            <p className="mt-1 break-words opacity-95">{runtimeStep.error_message}</p>
          ) : null}
        </div>
      ) : null}

      {/* Attempt history */}
      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <h4 className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
            <RotateCw className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
            Attempt history ({stepAttempts.length})
          </h4>
          {onFilterEventsByStep ? (
            <button
              type="button"
              onClick={() => onFilterEventsByStep(stepId)}
              className="text-[11px] font-medium text-[var(--accent)] hover:underline"
            >
              View step events
            </button>
          ) : null}
        </div>

        {stepAttempts.length === 0 ? (
          <p className="text-[var(--text-muted)]">No attempts recorded for this step.</p>
        ) : (
          <ul className="space-y-2">
            {stepAttempts.map((att, idx) => {
              const attMeta = getStepStatusMeta(att.status);
              const kind = classifyAttemptLabel(att, idx, stepAttempts);
              const isSelected = selectedAttemptId === att.attempt_id;
              return (
                <li key={att.attempt_id}>
                  <button
                    type="button"
                    onClick={() => onSelectAttempt(isSelected ? null : att.attempt_id)}
                    className={`w-full rounded-[var(--radius-md)] border p-2.5 text-left transition-colors ${
                      isSelected
                        ? "border-[var(--accent)] bg-[var(--accent-soft)]/50"
                        : "border-[var(--border-subtle)] bg-[var(--bg-canvas)] hover:border-[var(--border-strong)]"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <span className="font-mono font-semibold text-[var(--text-primary)]">
                        Attempt #{att.attempt_number}
                      </span>
                      <StatusBadge label={attMeta.label} tone={attMeta.tone} />
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-secondary)]">
                      <span>{kind.label}</span>
                      <span>·</span>
                      <span className="font-mono">
                        {formatDuration(att.started_at, att.finished_at)}
                      </span>
                    </div>
                    <div className="mt-1 font-mono text-[10px] text-[var(--text-muted)]">
                      Started: {formatTimestamp(att.started_at)}
                    </div>
                    {att.error_code || att.error_message ? (
                      <p className="mt-1.5 break-words rounded bg-[var(--status-danger-bg)] px-2 py-1 font-mono text-[11px] text-[var(--status-danger-fg)]">
                        {att.error_code ? `[${att.error_code}] ` : ""}
                        {att.error_message ?? ""}
                      </p>
                    ) : null}
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {runtimeStep?.output !== null && runtimeStep?.output !== undefined ? (
        <SafeJsonInspector value={runtimeStep.output} label="Step output (redacted)" />
      ) : null}

      {stepDef?.depends_on.some((dep) => dep.when) || stepDef?.join_policy === "all_settled" ? (
        <details className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
          <summary className="cursor-pointer font-medium text-[var(--text-secondary)]">
            Branching &amp; join contract
          </summary>
          <div className="mt-2 space-y-1.5">
            {stepDef.join_policy ? (
              <p className="font-mono text-[11px] text-[var(--text-secondary)]">
                Join policy: {stepDef.join_policy}
              </p>
            ) : null}
            {stepDef.depends_on
              .filter((dep) => dep.when)
              .map((dep) => (
                <p
                  key={`${dep.step_id}-${dep.when?.output_key}`}
                  className="font-mono text-[11px] text-[var(--status-warning-fg)]"
                >
                  {dep.step_id}.{dep.when?.output_key} {dep.when?.operator}{" "}
                  {dep.when?.operator === "truthy" || dep.when?.operator === "falsy"
                    ? ""
                    : JSON.stringify(dep.when?.value)}
                </p>
              ))}
          </div>
        </details>
      ) : null}

      {stepDef?.retry_policy ? (
        <details className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
          <summary className="cursor-pointer font-medium text-[var(--text-secondary)]">
            Declared retry &amp; timeout config
          </summary>
          <dl className="mt-2 grid grid-cols-2 gap-2">
            <div>
              <dt className="text-[var(--text-muted)]">Max attempts</dt>
              <dd className="font-mono">{stepDef.retry_policy.max_attempts}</dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Backoff</dt>
              <dd className="font-mono">
                {stepDef.retry_policy.initial_delay_seconds}s ×{" "}
                {stepDef.retry_policy.backoff_multiplier}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Attempt timeout</dt>
              <dd className="font-mono">
                {stepDef.retry_policy.attempt_timeout_seconds !== null
                  ? `${stepDef.retry_policy.attempt_timeout_seconds}s`
                  : "Not set"}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Operation timeout</dt>
              <dd className="font-mono">
                {stepDef.retry_policy.operation_timeout_seconds !== null
                  ? `${stepDef.retry_policy.operation_timeout_seconds}s`
                  : "Not set"}
              </dd>
            </div>
          </dl>
        </details>
      ) : null}
    </div>
  );
}
