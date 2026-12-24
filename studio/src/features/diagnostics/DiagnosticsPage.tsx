import { RequireSession } from "@/features/auth/RequireSession";
import { useRuntimeHealthQuery, useRuntimeStatusQuery } from "@/lib/query/hooks";
import { StudioApiError } from "@/lib/api/errors";
import { Button } from "@/components/ui/Button";
import { ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-4 py-2.5 text-sm last:border-b-0">
      <dt className="text-[var(--text-secondary)]">{label}</dt>
      <dd className="font-mono text-xs font-medium text-[var(--text-primary)]">{value}</dd>
    </div>
  );
}

function DiagnosticsContent() {
  const healthQuery = useRuntimeHealthQuery();
  const statusQuery = useRuntimeStatusQuery();
  const status = statusQuery.data;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-[var(--text-secondary)]">
          Safe, read-only runtime status reported by the local API.
        </p>
        <Button
          size="sm"
          variant="secondary"
          disabled={statusQuery.isFetching}
          onClick={() => {
            void healthQuery.refetch();
            void statusQuery.refetch();
          }}
        >
          {statusQuery.isFetching ? "Refreshing…" : "Run status check"}
        </Button>
      </div>

      {statusQuery.isLoading ? (
        <LoadingSkeleton rows={6} />
      ) : statusQuery.isError ? (
        <ErrorState
          title="Unable to retrieve runtime diagnostics"
          message={
            statusQuery.error instanceof StudioApiError
              ? statusQuery.error.message
              : "Runtime status endpoint failed."
          }
          code={statusQuery.error instanceof StudioApiError ? statusQuery.error.code : undefined}
          requestId={
            statusQuery.error instanceof StudioApiError ? statusQuery.error.requestId : undefined
          }
          onRetry={() => void statusQuery.refetch()}
        />
      ) : status ? (
        <div className="grid gap-6 lg:grid-cols-2">
          <section className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <h2 className="border-b border-[var(--border-subtle)] px-4 py-3 text-sm font-semibold text-[var(--text-primary)]">
              Service &amp; Database
            </h2>
            <dl>
              <Row
                label="Health endpoint"
                value={
                  healthQuery.data?.status === "ok" ? (
                    <StatusBadge label="OK" tone="success" />
                  ) : (
                    <StatusBadge label="Unreachable" tone="danger" />
                  )
                }
              />
              <Row label="Runtime version" value={`v${status.version}`} />
              <Row label="Database exists" value={status.database_exists ? "Yes" : "No"} />
              <Row label="Service open" value={status.is_open ? "Yes" : "No"} />
              <Row label="Owns database lock" value={status.owns_database ? "Yes" : "No"} />
              <Row label="Read-only mode" value={status.read_only ? "Yes" : "No"} />
              <Row
                label="Active execution slot"
                value={status.active_execution ? "Busy" : "Idle"}
              />
              <Row label="Max concurrency" value={status.max_concurrency} />
              <Row label="Security policy" value={`${status.policy_id}@${status.policy_version}`} />
              <Row label="Telemetry enabled" value={status.telemetry_enabled ? "Yes" : "No"} />
              <Row
                label="Database filesystem path"
                value={<span className="text-[var(--text-muted)]">Hidden in UI</span>}
              />
            </dl>
          </section>

          <section className="space-y-4">
            <div className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
              <h2 className="border-b border-[var(--border-subtle)] px-4 py-3 text-sm font-semibold text-[var(--text-primary)]">
                Optional Runtime Components
              </h2>
              <dl>
                {Object.entries(status.dependencies).map(([name, installed]) => (
                  <Row
                    key={name}
                    label={name.toUpperCase()}
                    value={
                      <StatusBadge
                        label={installed ? "Installed" : "Not installed"}
                        tone={installed ? "success" : "neutral"}
                        icon="none"
                      />
                    }
                  />
                ))}
              </dl>
            </div>

            <Notice tone="info" title="Diagnostic scope">
              Raw local filesystem paths, provider credentials, environment variables, and stack
              traces are intentionally excluded from this view. Note: SQLite{" "}
              <code>PRAGMA integrity_check</code> is available via the CLI (
              <code>agentruntime db check</code>) and is not currently exposed as a REST endpoint.
            </Notice>
          </section>
        </div>
      ) : null}
    </div>
  );
}

export function DiagnosticsPage() {
  return (
    <RequireSession>
      <DiagnosticsContent />
    </RequireSession>
  );
}
