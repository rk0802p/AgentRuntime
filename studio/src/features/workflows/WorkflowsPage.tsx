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
  const [searchTerm, setSearchTerm] = useState("");
  const limit = STUDIO_CONFIG.defaultPageSize;

  const trimmedSearch = searchTerm.trim();
  const query = useWorkflowsQuery({
    limit,
    offset,
    search: trimmedSearch || null,
  });
  const workflows = useMemo(() => query.data?.items ?? [], [query.data]);
  const totalCount = query.data?.totalCount ?? null;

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
            value={searchTerm}
            onChange={(e) => {
              setSearchTerm(e.target.value);
              setOffset(0);
            }}
            placeholder="Search workflows by name, ID, or hash"
            aria-label="Search workflows"
            className="pl-8"
          />
        </div>
      </div>

      {trimmedSearch ? (
        <p className="text-xs text-[var(--text-muted)]">
          Showing server-filtered results matching &ldquo;{trimmedSearch}&rdquo;.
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
          title={
            trimmedSearch
              ? "No workflows match your search"
              : offset === 0
                ? "No workflows registered"
                : "No more workflows on this page"
          }
          description={
            trimmedSearch
              ? "Try a different workflow name, version ID, or definition hash."
              : offset === 0
                ? "Register a workflow using the Python SDK, CLI, or reference examples to inspect it here."
                : "Return to the previous page to see earlier workflow versions."
          }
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
                {workflows.map((wf) => (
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
            totalCount={totalCount}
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
