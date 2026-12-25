import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ChevronRight, Lock, Send } from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useAuth } from "@/features/auth/AuthContext";
import { useRunsQuery, useWorkflowDetailQuery } from "@/lib/query/hooks";
import { StudioApiError } from "@/lib/api/errors";
import { formatTimestamp, getRunStatusMeta } from "@/lib/formatting/format";
import { Button } from "@/components/ui/Button";
import { CodeId } from "@/components/ui/CodeId";
import { SafeJsonInspector } from "@/components/ui/SafeJsonInspector";
import { EmptyState, ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { WorkflowDagCanvas } from "@/features/workflows/graph/WorkflowDagCanvas";
import { getStepHandlerLabel } from "@/features/workflows/graph/workflowGraph";
import { SubmitRunDialog } from "@/features/runs/components/SubmitRunDialog";

function WorkflowDetailContent() {
  const { workflowId = "" } = useParams<{ workflowId: string }>();
  const { hasCapability } = useAuth();
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [submitOpen, setSubmitOpen] = useState(false);

  const detailQuery = useWorkflowDetailQuery(workflowId);
  const workflow = detailQuery.data;

  const runsQuery = useRunsQuery({
    limit: 20,
    offset: 0,
    status: null,
    workflowName: workflow?.name ?? null,
    pollIfActive: false,
  });

  const matchingVersionRuns = useMemo(() => {
    if (!workflow || !runsQuery.data) return [];
    return runsQuery.data.items.filter(
      (r) => r.workflow_version_id === workflow.workflow_version_id,
    );
  }, [runsQuery.data, workflow]);

  const selectedStep = useMemo(() => {
    if (!workflow || !selectedStepId) return null;
    return workflow.definition.steps.find((s) => s.id === selectedStepId) ?? null;
  }, [selectedStepId, workflow]);

  if (detailQuery.isLoading) {
    return <LoadingSkeleton rows={8} />;
  }

  if (detailQuery.isError || !workflow) {
    const err = detailQuery.error;
    return (
      <div className="space-y-4">
        <Link
          to="/workflows"
          className="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to Workflows
        </Link>
        <ErrorState
          title="Unable to load workflow definition"
          message={
            err instanceof StudioApiError ? err.message : "Workflow detail could not be retrieved."
          }
          code={err instanceof StudioApiError ? err.code : undefined}
          requestId={err instanceof StudioApiError ? err.requestId : undefined}
          onRetry={() => void detailQuery.refetch()}
        />
      </div>
    );
  }

  const def = workflow.definition;
  const totalDeps = def.steps.reduce((acc, s) => acc + s.depends_on.length, 0);

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <Link
          to="/workflows"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Workflows
        </Link>

        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-xl font-semibold text-[var(--text-primary)]">{workflow.name}</h2>
              <span className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-xs text-[var(--text-secondary)]">
                v{workflow.version}
              </span>
              <span className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-0.5 text-[11px] text-[var(--text-muted)]">
                <Lock className="h-3 w-3" aria-hidden="true" />
                Immutable definition
              </span>
            </div>
            {def.description ? (
              <p className="max-w-2xl text-sm text-[var(--text-secondary)]">{def.description}</p>
            ) : (
              <p className="text-xs italic text-[var(--text-muted)]">
                No description declared in workflow definition.
              </p>
            )}
          </div>

          <div className="flex flex-col items-start gap-2 text-xs text-[var(--text-secondary)] sm:items-end">
            <Button
              size="sm"
              variant="primary"
              disabled={!hasCapability("submit_run")}
              title={
                hasCapability("submit_run")
                  ? "Submit a new durable run pinned to this exact workflow version"
                  : "Requires executor or operator role"
              }
              onClick={() => setSubmitOpen(true)}
            >
              <Send className="h-3.5 w-3.5" aria-hidden="true" />
              Submit Run
            </Button>
            <div className="flex items-center gap-1.5">
              <span className="text-[var(--text-muted)]">Version ID</span>
              <CodeId value={workflow.workflow_version_id} label="workflow version ID" />
            </div>
            <div className="flex items-center gap-1.5">
              <span className="text-[var(--text-muted)]">Hash</span>
              <CodeId value={workflow.definition_hash} head={10} tail={6} label="definition hash" />
            </div>
          </div>
        </div>
      </div>

      {/* Compact summary row */}
      <dl className="grid grid-cols-2 gap-3 rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs sm:grid-cols-4">
        <div>
          <dt className="text-[var(--text-muted)]">Declared steps</dt>
          <dd className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
            {def.steps.length}
          </dd>
        </div>
        <div>
          <dt className="text-[var(--text-muted)]">Dependencies</dt>
          <dd className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
            {totalDeps}
          </dd>
        </div>
        <div>
          <dt className="text-[var(--text-muted)]">Max concurrency</dt>
          <dd className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
            {def.runtime?.max_concurrency ?? "—"}
          </dd>
        </div>
        <div>
          <dt className="text-[var(--text-muted)]">Registered</dt>
          <dd className="mt-0.5 font-mono text-xs text-[var(--text-primary)]">
            {formatTimestamp(workflow.created_at)}
          </dd>
        </div>
      </dl>

      <Notice tone="info" title="Static definition view">
        This graph displays the declared immutable workflow structure only. Runtime step statuses
        are shown inside the Run Inspector for a specific execution.
      </Notice>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">
        <WorkflowDagCanvas
          definition={def}
          selectedStepId={selectedStepId}
          onSelectStep={setSelectedStepId}
          heightClass="h-[420px]"
        />

        <aside
          aria-label="Selected step definition inspector"
          className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
        >
          {selectedStep ? (
            <div className="space-y-4 text-xs">
              <div className="border-b border-[var(--border-subtle)] pb-2.5">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="truncate font-mono text-sm font-semibold text-[var(--text-primary)]">
                    {selectedStep.id}
                  </h3>
                  <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[10px] uppercase text-[var(--text-secondary)]">
                    {selectedStep.type}
                  </span>
                </div>
                <p className="mt-1 text-[var(--text-secondary)]">
                  {getStepHandlerLabel(selectedStep)}
                </p>
                {selectedStep.description ? (
                  <p className="mt-1.5 text-[var(--text-muted)]">{selectedStep.description}</p>
                ) : null}
              </div>

              <dl className="grid grid-cols-2 gap-2.5">
                <div>
                  <dt className="text-[var(--text-muted)]">Approval</dt>
                  <dd className="mt-0.5 font-medium text-[var(--text-primary)]">
                    {selectedStep.approval === "required" ? "Required" : "None"}
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Max attempts</dt>
                  <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                    {selectedStep.retry_policy?.max_attempts ?? 1}
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Step timeout</dt>
                  <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                    {selectedStep.timeout_seconds !== null
                      ? `${selectedStep.timeout_seconds}s`
                      : "Not set"}
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Attempt timeout</dt>
                  <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                    {selectedStep.retry_policy?.attempt_timeout_seconds !== null &&
                    selectedStep.retry_policy?.attempt_timeout_seconds !== undefined
                      ? `${selectedStep.retry_policy.attempt_timeout_seconds}s`
                      : "Not set"}
                  </dd>
                </div>
              </dl>

              <div>
                <h4 className="mb-1 font-medium text-[var(--text-secondary)]">
                  Dependencies ({selectedStep.depends_on.length})
                </h4>
                {selectedStep.depends_on.length === 0 ? (
                  <p className="text-[var(--text-muted)]">Root step (no upstream dependencies).</p>
                ) : (
                  <ul className="space-y-1">
                    {selectedStep.depends_on.map((dep) => (
                      <li key={dep.step_id}>
                        <button
                          type="button"
                          onClick={() => setSelectedStepId(dep.step_id)}
                          className="inline-flex items-center gap-1 font-mono text-[var(--accent)] hover:underline"
                        >
                          <span>{dep.step_id}</span>
                          {dep.required_output ? (
                            <span className="text-[var(--text-muted)]">
                              ({dep.required_output})
                            </span>
                          ) : null}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div>
                <h4 className="mb-1 font-medium text-[var(--text-secondary)]">
                  Declared outputs ({selectedStep.outputs.length})
                </h4>
                {selectedStep.outputs.length === 0 ? (
                  <p className="text-[var(--text-muted)]">None declared.</p>
                ) : (
                  <div className="flex flex-wrap gap-1">
                    {selectedStep.outputs.map((out) => (
                      <span
                        key={out}
                        className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-primary)]"
                      >
                        {out}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {Object.keys(selectedStep.input_refs).length > 0 ? (
                <div>
                  <h4 className="mb-1 font-medium text-[var(--text-secondary)]">
                    Input references
                  </h4>
                  <ul className="space-y-1 font-mono text-[11px]">
                    {Object.entries(selectedStep.input_refs).map(([k, ref]) => (
                      <li key={k} className="text-[var(--text-secondary)]">
                        <span className="text-[var(--text-primary)]">{k}</span> ← {ref.step_id}.
                        {ref.output_key}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {Object.keys(selectedStep.inputs).length > 0 ? (
                <SafeJsonInspector value={selectedStep.inputs} label="Static inputs" />
              ) : null}
            </div>
          ) : (
            <EmptyState
              title="Select a step"
              description="Click any node in the graph or choose a step chip below the canvas to inspect its declared configuration."
            />
          )}
        </aside>
      </div>

      {/* Associated runs for this exact workflow version */}
      <section className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            Runs for this workflow version
          </h3>
          <span className="text-[11px] text-[var(--text-muted)]">
            Filtered from the latest 20 runs named &ldquo;{workflow.name}&rdquo;
          </span>
        </div>

        {runsQuery.isLoading ? (
          <LoadingSkeleton rows={2} />
        ) : matchingVersionRuns.length === 0 ? (
          <EmptyState
            title="No recent runs for this exact version"
            description="Only runs matching this workflow_version_id appear here so older or newer versions are never mixed."
          />
        ) : (
          <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <table className="min-w-full divide-y divide-[var(--border-subtle)] text-left text-sm">
              <thead className="bg-[var(--bg-surface-muted)] text-xs font-medium text-[var(--text-secondary)]">
                <tr>
                  <th className="px-4 py-2">Run ID</th>
                  <th className="px-4 py-2">Status</th>
                  <th className="px-4 py-2">Created</th>
                  <th className="px-4 py-2 text-right">Inspect</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {matchingVersionRuns.map((r) => {
                  const meta = getRunStatusMeta(r.status);
                  return (
                    <tr key={r.run_id} className="hover:bg-[var(--bg-canvas)]">
                      <td className="px-4 py-2">
                        <CodeId value={r.run_id} label="run ID" />
                      </td>
                      <td className="px-4 py-2">
                        <StatusBadge label={meta.label} tone={meta.tone} />
                      </td>
                      <td className="whitespace-nowrap px-4 py-2 font-mono text-xs text-[var(--text-secondary)]">
                        {formatTimestamp(r.created_at)}
                      </td>
                      <td className="px-4 py-2 text-right">
                        <Link
                          to={`/runs/${encodeURIComponent(r.run_id)}`}
                          className="inline-flex items-center gap-0.5 text-xs font-medium text-[var(--accent)] hover:underline"
                        >
                          Open
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <details className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
        <summary className="cursor-pointer text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]">
          Canonical workflow JSON definition (read-only)
        </summary>
        <div className="mt-3">
          <SafeJsonInspector
            value={workflow.definition}
            label="Canonical WorkflowDefinition"
            defaultOpenDepth={1}
          />
        </div>
      </details>

      <SubmitRunDialog open={submitOpen} workflow={workflow} onClose={() => setSubmitOpen(false)} />
    </div>
  );
}

export function WorkflowDetailPage() {
  return (
    <RequireSession>
      <WorkflowDetailContent />
    </RequireSession>
  );
}
