import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import {
  useMetricsQuery,
  useRunsQuery,
  useRuntimeHealthQuery,
  useRuntimeStatusQuery,
} from "@/lib/query/hooks";
import { StudioApiError } from "@/lib/api/errors";
import {
  formatDuration,
  formatPercent,
  formatTimestamp,
  getRunStatusMeta,
} from "@/lib/formatting/format";
import { CodeId } from "@/components/ui/CodeId";
import { EmptyState, ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";

function MetricItem({
  label,
  value,
  hint,
}: {
  label: string;
  value: string | number;
  hint?: string;
}) {
  return (
    <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3.5">
      <div className="text-xs font-medium text-[var(--text-muted)]">{label}</div>
      <div className="mt-1 font-mono text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
        {value}
      </div>
      {hint ? <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">{hint}</div> : null}
    </div>
  );
}

function OverviewContent() {
  const healthQuery = useRuntimeHealthQuery();
  const statusQuery = useRuntimeStatusQuery();
  const metricsQuery = useMetricsQuery();
  const recentRunsQuery = useRunsQuery({
    limit: 8,
    offset: 0,
    status: null,
    workflowName: null,
    pollIfActive: true,
  });

  const metrics = metricsQuery.data;
  const status = statusQuery.data;
  const recentRuns = recentRunsQuery.data?.items ?? [];

  const attentionCount = metrics
    ? metrics.runs_waiting_approval + metrics.runs_waiting_reconciliation
    : null;

  return (
    <div className="space-y-6">
      {healthQuery.isError ? (
        <Notice tone="danger" title="Runtime API unreachable">
          The local AgentRuntime server did not respond to <code>/health</code>. Verify that the API
          is running on <code>127.0.0.1</code>.
        </Notice>
      ) : null}

      {/* Authoritative DB-wide metrics from GET /api/v1/metrics */}
      <section aria-labelledby="overview-metrics-heading" className="space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2
            id="overview-metrics-heading"
            className="text-sm font-semibold text-[var(--text-primary)]"
          >
            Runtime Summary
          </h2>
          <span className="text-xs text-[var(--text-muted)]">
            Authoritative counts from SQLite via <code>GET /api/v1/metrics</code>
          </span>
        </div>

        {metricsQuery.isLoading ? (
          <LoadingSkeleton rows={2} />
        ) : metricsQuery.isError ? (
          <ErrorState
            title="Unable to load runtime metrics"
            message={
              metricsQuery.error instanceof StudioApiError
                ? metricsQuery.error.message
                : "Metrics endpoint returned an unexpected error."
            }
            code={
              metricsQuery.error instanceof StudioApiError ? metricsQuery.error.code : undefined
            }
            requestId={
              metricsQuery.error instanceof StudioApiError
                ? metricsQuery.error.requestId
                : undefined
            }
            onRetry={() => void metricsQuery.refetch()}
          />
        ) : metrics ? (
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <MetricItem
              label="Total Runs"
              value={metrics.runs_created}
              hint={`${metrics.terminal_runs} terminal`}
            />
            <MetricItem
              label="Succeeded"
              value={metrics.successful_runs}
              hint={`Completion rate: ${formatPercent(metrics.completion_rate)}`}
            />
            <MetricItem
              label="Failed"
              value={metrics.failed_runs}
              hint={`${metrics.cancelled_runs} cancelled`}
            />
            <MetricItem
              label="Needs Attention"
              value={attentionCount ?? "—"}
              hint={`${metrics.runs_waiting_approval} approval · ${metrics.runs_waiting_reconciliation} reconcile`}
            />
          </div>
        ) : (
          <Notice tone="info">Metrics are unavailable.</Notice>
        )}
      </section>

      {/* Safe runtime metadata */}
      {status ? (
        <section
          aria-labelledby="overview-runtime-heading"
          className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2
              id="overview-runtime-heading"
              className="text-sm font-semibold text-[var(--text-primary)]"
            >
              Connected Engine
            </h2>
            <Link
              to="/diagnostics"
              className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent)] hover:underline"
            >
              View diagnostics
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>
          <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-2 text-xs sm:grid-cols-4">
            <div>
              <dt className="text-[var(--text-muted)]">Version</dt>
              <dd className="font-mono font-medium text-[var(--text-primary)]">
                v{status.version}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Max Concurrency</dt>
              <dd className="font-mono font-medium text-[var(--text-primary)]">
                {status.max_concurrency}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Security Policy</dt>
              <dd className="truncate font-mono font-medium text-[var(--text-primary)]">
                {status.policy_id}@{status.policy_version}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--text-muted)]">Telemetry</dt>
              <dd className="font-medium text-[var(--text-primary)]">
                {status.telemetry_enabled ? "Enabled" : "Disabled"}
              </dd>
            </div>
          </dl>
        </section>
      ) : null}

      {/* Recent runs */}
      <section aria-labelledby="overview-runs-heading" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2
            id="overview-runs-heading"
            className="text-sm font-semibold text-[var(--text-primary)]"
          >
            Recent Runs
          </h2>
          <Link
            to="/runs"
            className="inline-flex items-center gap-1 text-xs font-medium text-[var(--accent)] hover:underline"
          >
            View all runs
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        </div>

        {recentRunsQuery.isLoading ? (
          <LoadingSkeleton rows={4} />
        ) : recentRunsQuery.isError ? (
          <ErrorState
            title="Unable to load recent runs"
            message={
              recentRunsQuery.error instanceof StudioApiError
                ? recentRunsQuery.error.message
                : "Runs endpoint returned an unexpected error."
            }
            code={
              recentRunsQuery.error instanceof StudioApiError
                ? recentRunsQuery.error.code
                : undefined
            }
            requestId={
              recentRunsQuery.error instanceof StudioApiError
                ? recentRunsQuery.error.requestId
                : undefined
            }
            onRetry={() => void recentRunsQuery.refetch()}
          />
        ) : recentRuns.length === 0 ? (
          <EmptyState
            title="No workflow runs recorded"
            description="The connected SQLite database currently contains zero workflow runs. Execute a workflow using the Python SDK, CLI, or reference examples to inspect execution history here."
          />
        ) : (
          <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <table className="min-w-full divide-y divide-[var(--border-subtle)] text-left text-sm">
              <thead className="bg-[var(--bg-surface-muted)] text-xs font-medium text-[var(--text-secondary)]">
                <tr>
                  <th className="px-4 py-2.5">Run ID</th>
                  <th className="px-4 py-2.5">Workflow</th>
                  <th className="px-4 py-2.5">Status</th>
                  <th className="px-4 py-2.5">Created</th>
                  <th className="px-4 py-2.5">Duration</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {recentRuns.map((run) => {
                  const meta = getRunStatusMeta(run.status);
                  return (
                    <tr key={run.run_id} className="hover:bg-[var(--bg-canvas)]">
                      <td className="px-4 py-2.5">
                        <CodeId value={run.run_id} label="run ID" />
                      </td>
                      <td className="px-4 py-2.5">
                        <Link
                          to={`/runs/${encodeURIComponent(run.run_id)}`}
                          className="font-medium text-[var(--text-primary)] hover:text-[var(--accent)] hover:underline"
                        >
                          {run.workflow_name}
                        </Link>
                        <span className="ml-1.5 font-mono text-xs text-[var(--text-muted)]">
                          v{run.workflow_version}
                        </span>
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusBadge label={meta.label} tone={meta.tone} />
                      </td>
                      <td className="whitespace-nowrap px-4 py-2.5 font-mono text-xs text-[var(--text-secondary)]">
                        {formatTimestamp(run.created_at)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-2.5 font-mono text-xs text-[var(--text-secondary)]">
                        {formatDuration(run.started_at, run.finished_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

export function OverviewPage() {
  return (
    <RequireSession>
      <OverviewContent />
    </RequireSession>
  );
}
