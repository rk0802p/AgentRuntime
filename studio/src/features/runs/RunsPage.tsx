import { useState } from "react";
import { Link } from "react-router-dom";
import { ChevronRight } from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useRunsQuery } from "@/lib/query/hooks";
import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { StudioApiError } from "@/lib/api/errors";
import {
  formatDuration,
  formatTimestamp,
  getRunStatusMeta,
  KNOWN_RUN_STATUS_OPTIONS,
} from "@/lib/formatting/format";
import { CodeId } from "@/components/ui/CodeId";
import { Input, Select } from "@/components/ui/Inputs";
import { Button } from "@/components/ui/Button";
import { EmptyState, ErrorState, LoadingSkeleton, Pagination } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";

function RunsContent() {
  const [offset, setOffset] = useState(0);
  const [statusFilter, setStatusFilter] = useState("");
  const [workflowFilter, setWorkflowFilter] = useState("");
  const [appliedWorkflowFilter, setAppliedWorkflowFilter] = useState("");
  const limit = STUDIO_CONFIG.defaultPageSize;

  const query = useRunsQuery({
    limit,
    offset,
    status: statusFilter || null,
    workflowName: appliedWorkflowFilter || null,
    pollIfActive: true,
  });

  const runs = query.data?.items ?? [];
  const totalCount = query.data?.totalCount ?? null;
  const hasFilters = Boolean(statusFilter || appliedWorkflowFilter);

  function applyWorkflowFilter() {
    setOffset(0);
    setAppliedWorkflowFilter(workflowFilter.trim());
  }

  function clearFilters() {
    setOffset(0);
    setStatusFilter("");
    setWorkflowFilter("");
    setAppliedWorkflowFilter("");
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <div className="w-48 space-y-1">
            <label
              htmlFor="runs-status-filter"
              className="block text-xs font-medium text-[var(--text-secondary)]"
            >
              Status
            </label>
            <Select
              id="runs-status-filter"
              value={statusFilter}
              onChange={(e) => {
                setOffset(0);
                setStatusFilter(e.target.value);
              }}
            >
              <option value="">All statuses</option>
              {KNOWN_RUN_STATUS_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </Select>
          </div>

          <form
            className="flex items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              applyWorkflowFilter();
            }}
          >
            <div className="w-56 space-y-1">
              <label
                htmlFor="runs-workflow-filter"
                className="block text-xs font-medium text-[var(--text-secondary)]"
              >
                Workflow name
              </label>
              <Input
                id="runs-workflow-filter"
                value={workflowFilter}
                onChange={(e) => setWorkflowFilter(e.target.value)}
                placeholder="Exact workflow name"
              />
            </div>
            <Button type="submit" variant="secondary">
              Apply
            </Button>
          </form>

          {hasFilters ? (
            <Button variant="ghost" onClick={clearFilters}>
              Clear filters
            </Button>
          ) : null}
        </div>

        <p className="text-xs text-[var(--text-muted)]">
          Read-only execution history · Active runs auto-refresh every 5s
        </p>
      </div>

      {query.isLoading ? (
        <LoadingSkeleton rows={6} />
      ) : query.isError ? (
        <ErrorState
          title="Unable to load runs"
          message={
            query.error instanceof StudioApiError
              ? query.error.message
              : "Run listing request failed."
          }
          code={query.error instanceof StudioApiError ? query.error.code : undefined}
          requestId={query.error instanceof StudioApiError ? query.error.requestId : undefined}
          onRetry={() => void query.refetch()}
        />
      ) : runs.length === 0 ? (
        <EmptyState
          title={hasFilters ? "No runs match the active filters" : "No workflow runs recorded"}
          description={
            hasFilters
              ? "Try clearing the status or workflow name filter to inspect all runs."
              : "Run a workflow via the Python SDK or CLI to populate execution history."
          }
          action={
            hasFilters ? (
              <Button size="sm" variant="secondary" onClick={clearFilters}>
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <table className="min-w-full divide-y divide-[var(--border-subtle)] text-left text-sm">
              <thead className="bg-[var(--bg-surface-muted)] text-xs font-medium text-[var(--text-secondary)]">
                <tr>
                  <th className="px-4 py-2.5">Run ID</th>
                  <th className="px-4 py-2.5">Workflow</th>
                  <th className="px-4 py-2.5">Status</th>
                  <th className="px-4 py-2.5">Created</th>
                  <th className="px-4 py-2.5">Completed</th>
                  <th className="px-4 py-2.5">Duration</th>
                  <th className="px-4 py-2.5">Error</th>
                  <th className="px-4 py-2.5 text-right">Inspect</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {runs.map((run) => {
                  const meta = getRunStatusMeta(run.status);
                  return (
                    <tr key={run.run_id} className="hover:bg-[var(--bg-canvas)]">
                      <td className="px-4 py-2.5">
                        <CodeId value={run.run_id} label="run ID" />
                      </td>
                      <td className="px-4 py-2.5">
                        <Link
                          to={`/workflows/${encodeURIComponent(run.workflow_version_id)}`}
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
                        {formatTimestamp(run.finished_at)}
                      </td>
                      <td className="whitespace-nowrap px-4 py-2.5 font-mono text-xs text-[var(--text-secondary)]">
                        {formatDuration(run.started_at, run.finished_at)}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-xs text-[var(--status-danger-fg)]">
                        {run.error_code ?? <span className="text-[var(--text-muted)]">—</span>}
                      </td>
                      <td className="whitespace-nowrap px-4 py-2.5 text-right">
                        <Link
                          to={`/runs/${encodeURIComponent(run.run_id)}`}
                          className="inline-flex items-center gap-0.5 text-xs font-medium text-[var(--accent)] hover:underline"
                        >
                          Inspect
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <Pagination
            offset={offset}
            limit={limit}
            itemCount={runs.length}
            totalCount={totalCount}
            onChangeOffset={setOffset}
            disabled={query.isFetching}
          />
        </>
      )}
    </div>
  );
}

export function RunsPage() {
  return (
    <RequireSession>
      <RunsContent />
    </RequireSession>
  );
}
