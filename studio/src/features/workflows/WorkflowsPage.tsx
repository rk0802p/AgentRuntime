import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ChevronRight, Search } from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useWorkflowsQuery } from "@/lib/query/hooks";
import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { StudioApiError } from "@/lib/api/errors";
import { formatTimestamp } from "@/lib/formatting/format";
import { CodeId } from "@/components/ui/CodeId";
import { Input } from "@/components/ui/Inputs";
import { EmptyState, ErrorState, LoadingSkeleton, Pagination } from "@/components/ui/States";

function WorkflowsContent() {
  const [offset, setOffset] = useState(0);
  const [localFilter, setLocalFilter] = useState("");
  const limit = STUDIO_CONFIG.defaultPageSize;

  const query = useWorkflowsQuery({ limit, offset });
  const workflows = useMemo(() => query.data ?? [], [query.data]);

  // Client-side filter applies ONLY to the currently loaded page because the
  // REST API does not expose a search query parameter on GET /api/v1/workflows.
  const filtered = useMemo(() => {
    const term = localFilter.trim().toLowerCase();
    if (!term) {
      return workflows;
    }
    return workflows.filter(
      (wf) =>
        wf.name.toLowerCase().includes(term) ||
        wf.workflow_version_id.toLowerCase().includes(term) ||
        wf.definition_hash.toLowerCase().includes(term),
    );
  }, [localFilter, workflows]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-[var(--text-secondary)]">
          Read-only catalog of registered immutable workflow versions.
        </p>
        <div className="relative w-full sm:w-72">
          <Search
            className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-[var(--text-muted)]"
            aria-hidden="true"
          />
          <Input
            type="search"
            value={localFilter}
            onChange={(e) => setLocalFilter(e.target.value)}
            placeholder="Filter loaded page by name or ID"
            aria-label="Filter loaded workflows page"
            className="pl-8"
          />
        </div>
      </div>

      {localFilter.trim() ? (
        <p className="text-xs text-[var(--text-muted)]">
          Filtering only the {workflows.length} workflow version(s) in the currently loaded page
          (server-side workflow search is not exposed by the API).
        </p>
      ) : null}

      {query.isLoading ? (
        <LoadingSkeleton rows={5} />
      ) : query.isError ? (
        <ErrorState
          title="Unable to load workflows"
          message={
            query.error instanceof StudioApiError
              ? query.error.message
              : "Workflow listing request failed."
          }
          code={query.error instanceof StudioApiError ? query.error.code : undefined}
          requestId={query.error instanceof StudioApiError ? query.error.requestId : undefined}
          onRetry={() => void query.refetch()}
        />
      ) : workflows.length === 0 ? (
        <EmptyState
          title={offset === 0 ? "No workflows registered" : "No more workflows on this page"}
          description={
            offset === 0
              ? "Register a workflow using the Python SDK, CLI, or reference examples to inspect it here."
              : "Return to the previous page to see earlier workflow versions."
          }
        />
      ) : filtered.length === 0 ? (
        <EmptyState
          title="No matches in loaded page"
          description="No workflow in the current page matches your filter term. Clear the filter or navigate pages."
        />
      ) : (
        <>
          <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <table className="min-w-full divide-y divide-[var(--border-subtle)] text-left text-sm">
              <thead className="bg-[var(--bg-surface-muted)] text-xs font-medium text-[var(--text-secondary)]">
                <tr>
                  <th className="px-4 py-2.5">Workflow</th>
                  <th className="px-4 py-2.5">Version ID</th>
                  <th className="px-4 py-2.5">Steps</th>
                  <th className="px-4 py-2.5">Definition Hash</th>
                  <th className="px-4 py-2.5">Created</th>
                  <th className="px-4 py-2.5 text-right">Inspect</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {filtered.map((wf) => (
                  <tr key={wf.workflow_version_id} className="hover:bg-[var(--bg-canvas)]">
                    <td className="px-4 py-2.5">
                      <Link
                        to={`/workflows/${encodeURIComponent(wf.workflow_version_id)}`}
                        className="font-medium text-[var(--text-primary)] hover:text-[var(--accent)] hover:underline"
                      >
                        {wf.name}
                      </Link>
                      <span className="ml-1.5 font-mono text-xs text-[var(--text-muted)]">
                        v{wf.version}
                      </span>
                    </td>
                    <td className="px-4 py-2.5">
                      <CodeId value={wf.workflow_version_id} label="workflow version ID" />
                    </td>
                    <td className="px-4 py-2.5 font-mono text-xs text-[var(--text-primary)]">
                      {wf.step_count}
                    </td>
                    <td className="px-4 py-2.5">
                      <CodeId
                        value={wf.definition_hash}
                        head={10}
                        tail={6}
                        label="definition hash"
                      />
                    </td>
                    <td className="whitespace-nowrap px-4 py-2.5 font-mono text-xs text-[var(--text-secondary)]">
                      {formatTimestamp(wf.created_at)}
                    </td>
                    <td className="whitespace-nowrap px-4 py-2.5 text-right">
                      <Link
                        to={`/workflows/${encodeURIComponent(wf.workflow_version_id)}`}
                        className="inline-flex items-center gap-0.5 text-xs font-medium text-[var(--accent)] hover:underline"
                      >
                        Inspect
                        <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pagination
            offset={offset}
            limit={limit}
            itemCount={workflows.length}
            onChangeOffset={setOffset}
            disabled={query.isFetching}
          />
        </>
      )}
    </div>
  );
}

export function WorkflowsPage() {
  return (
    <RequireSession>
      <WorkflowsContent />
    </RequireSession>
  );
}
