import { useState } from "react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useAuth } from "@/features/auth/AuthContext";
import { useRuntimeHealthQuery, useRuntimeStatusQuery } from "@/lib/query/hooks";
import { StudioApiError } from "@/lib/api/errors";
import { Button } from "@/components/ui/Button";
import { ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";
import type { DatabaseIntegrityResponse } from "@/types/api";

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-4 py-2.5 text-sm last:border-b-0">
      <dt className="text-[var(--text-secondary)]">{label}</dt>
      <dd className="font-mono text-xs font-medium text-[var(--text-primary)]">{value}</dd>
    </div>
  );
}

function DiagnosticsContent() {
  const { apiClient, identity } = useAuth();
  const healthQuery = useRuntimeHealthQuery();
  const statusQuery = useRuntimeStatusQuery();
  const status = statusQuery.data;
  const isOperator = identity?.role === "operator";

  const [dbCheckLoading, setDbCheckLoading] = useState(false);
  const [dbCheckResult, setDbCheckResult] = useState<DatabaseIntegrityResponse | null>(null);
  const [dbCheckError, setDbCheckError] = useState<string | null>(null);

  async function runDbIntegrityCheck() {
    setDbCheckLoading(true);
    setDbCheckError(null);
    try {
      const report = await apiClient.getDatabaseIntegrity();
      setDbCheckResult(report);
    } catch (err) {
      setDbCheckResult(null);
      setDbCheckError(
        err instanceof StudioApiError
          ? `${err.code}: ${err.message}`
          : "Database integrity check failed.",
      );
    } finally {
      setDbCheckLoading(false);
    }
  }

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

            <div className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
              <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-4 py-3">
                <h2 className="text-sm font-semibold text-[var(--text-primary)]">
                  SQLite Integrity Check
                </h2>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={!isOperator || dbCheckLoading}
                  onClick={() => void runDbIntegrityCheck()}
                >
                  {dbCheckLoading ? "Checking…" : "Run db check"}
                </Button>
              </div>
              <div className="space-y-2 px-4 py-3 text-xs text-[var(--text-secondary)]">
                {!isOperator ? (
                  <p>
                    Requires an <code>operator</code> token to run{" "}
                    <code>GET /api/v1/runtime/db-check</code>.
                  </p>
                ) : dbCheckError ? (
                  <p className="text-[var(--danger)]">{dbCheckError}</p>
                ) : dbCheckResult ? (
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span>Result:</span>
                      <StatusBadge
                        label={dbCheckResult.ok ? "OK" : "Issues found"}
                        tone={dbCheckResult.ok ? "success" : "danger"}
                      />
                    </div>
                    <p className="font-mono">
                      Messages: {dbCheckResult.integrity_messages.join(", ")}
                    </p>
                    <p className="font-mono">
                      Foreign-key violations: {dbCheckResult.foreign_key_violations.length}
                    </p>
                  </div>
                ) : (
                  <p>
                    Runs read-only <code>PRAGMA integrity_check</code> and{" "}
                    <code>PRAGMA foreign_key_check</code> on the local SQLite database.
                  </p>
                )}
              </div>
            </div>

            <Notice tone="info" title="Diagnostic scope">
              Raw local filesystem paths, provider credentials, environment variables, and stack
              traces are intentionally excluded from this view.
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
