import { useMemo, useState } from "react";
import { ShieldAlert, Wrench } from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useToolsQuery } from "@/lib/query/hooks";
import { StudioApiError } from "@/lib/api/errors";
import { EmptyState, ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";

function ToolsContent() {
  const toolsQuery = useToolsQuery();
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("all");

  const tools = useMemo(() => toolsQuery.data ?? [], [toolsQuery.data]);
  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return tools.filter((t) => {
      if (kindFilter !== "all" && t.kind !== kindFilter) return false;
      if (!q) return true;
      return t.name.toLowerCase().includes(q) || t.description.toLowerCase().includes(q);
    });
  }, [kindFilter, search, tools]);

  return (
    <div className="space-y-4">
      <Notice tone="info" title="Inventory ≠ Authorization">
        Tools and functions appearing in this registry are registered with the local runtime.
        Availability does not grant execution permission — AgentRuntime enforces default-deny
        security policies and human approval gates independently on every invocation.
      </Notice>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter registered tools…"
            aria-label="Filter registered tools"
            className="h-8 w-64 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)]"
          />
          <select
            value={kindFilter}
            onChange={(e) => setKindFilter(e.target.value)}
            aria-label="Filter by kind"
            className="h-8 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)]"
          >
            <option value="all">All kinds</option>
            <option value="tool">Tools</option>
            <option value="function">Functions</option>
          </select>
        </div>
        <span className="text-xs text-[var(--text-muted)]">
          Showing {filtered.length} of {tools.length} registered
        </span>
      </div>

      {toolsQuery.isLoading ? (
        <LoadingSkeleton rows={5} />
      ) : toolsQuery.isError ? (
        <ErrorState
          title="Unable to load tool inventory"
          message={
            toolsQuery.error instanceof StudioApiError
              ? toolsQuery.error.message
              : "Tool inventory request failed."
          }
          code={toolsQuery.error instanceof StudioApiError ? toolsQuery.error.code : undefined}
          requestId={
            toolsQuery.error instanceof StudioApiError ? toolsQuery.error.requestId : undefined
          }
          onRetry={() => void toolsQuery.refetch()}
        />
      ) : filtered.length === 0 ? (
        <EmptyState
          title="No registered tools found"
          description="No local tools or functions match the current filter."
        />
      ) : (
        <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          <table className="min-w-full divide-y divide-[var(--border-subtle)] text-left text-xs">
            <thead className="bg-[var(--bg-surface-muted)] font-medium text-[var(--text-secondary)]">
              <tr>
                <th className="px-4 py-2.5">Name</th>
                <th className="px-4 py-2.5">Kind</th>
                <th className="px-4 py-2.5">Version</th>
                <th className="px-4 py-2.5">Side Effect</th>
                <th className="px-4 py-2.5">Approval Flag</th>
                <th className="px-4 py-2.5">Description</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {filtered.map((tool) => (
                <tr key={`${tool.kind}:${tool.name}`} className="hover:bg-[var(--bg-canvas)]">
                  <td className="px-4 py-2.5 font-mono font-semibold text-[var(--text-primary)]">
                    <span className="inline-flex items-center gap-1.5">
                      <Wrench className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
                      {tool.name}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 capitalize text-[var(--text-secondary)]">
                    {tool.kind}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-[var(--text-secondary)]">
                    v{tool.version}
                  </td>
                  <td className="px-4 py-2.5">
                    <StatusBadge
                      label={tool.side_effect_category}
                      tone={
                        tool.side_effect_category === "read_only" ||
                        tool.side_effect_category === "pure"
                          ? "success"
                          : tool.side_effect_category === "external_write" ||
                              tool.side_effect_category === "destructive"
                            ? "warning"
                            : "reconcile"
                      }
                    />
                  </td>
                  <td className="px-4 py-2.5">
                    {tool.requires_approval ? (
                      <span className="inline-flex items-center gap-1 text-[var(--status-warning-fg)]">
                        <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />
                        Required
                      </span>
                    ) : (
                      <span className="text-[var(--text-muted)]">Policy-governed</span>
                    )}
                  </td>
                  <td className="max-w-md px-4 py-2.5 text-[var(--text-secondary)]">
                    {tool.description || "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function ToolsPage() {
  return (
    <RequireSession>
      <ToolsContent />
    </RequireSession>
  );
}
