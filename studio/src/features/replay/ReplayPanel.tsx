import { useState } from "react";
import { CheckCircle2, History, PlayCircle } from "lucide-react";
import { useReplayRunMutation } from "@/lib/query/hooks";
import { StudioApiError } from "@/lib/api/errors";
import { getReplayStatusMeta } from "@/lib/operations/actionPolicy";
import { Button } from "@/components/ui/Button";
import { CodeId } from "@/components/ui/CodeId";
import { EmptyState, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";
import type { ReplayResponse } from "@/types/api";

export interface ReplayPanelProps {
  runId: string;
}

/**
 * Side-effect-free historical replay verification panel.
 *
 * Calls POST /api/v1/runs/{run_id}/replay, which is exposed as HTTP POST by
 * the API contract but executes strictly read-only against persisted SQLite
 * history with zero live model, tool, or MCP side effects.
 */
export function ReplayPanel({ runId }: ReplayPanelProps) {
  const replayMutation = useReplayRunMutation();
  const [mode, setMode] = useState<"full_structured" | "metadata_only">("full_structured");
  const [report, setReport] = useState<ReplayResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [elapsedMs, setElapsedMs] = useState<number | null>(null);

  async function handleRunReplay() {
    if (replayMutation.isPending || !runId.trim()) return;
    setErrorMsg(null);
    const t0 = performance.now();
    try {
      const { result } = await replayMutation.mutateAsync({
        runId,
        body: { mode },
      });
      setElapsedMs(Math.round(performance.now() - t0));
      setReport(result);
    } catch (err) {
      setElapsedMs(null);
      setErrorMsg(err instanceof StudioApiError ? err.message : "Replay verification failed.");
    }
  }

  return (
    <div className="space-y-4">
      <Notice tone="info" title="Replay verification is NOT re-execution">
        Historical replay reconstructs recorded state strictly from persisted SQLite events and
        records. It never calls live models, never invokes registered tools, never opens MCP
        connections, and never modifies run state. (Use Resume in the Run Inspector to continue a
        non-terminal run.)
      </Notice>

      <div className="flex flex-wrap items-end justify-between gap-3 rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
        <div className="space-y-1">
          <label
            htmlFor="replay-mode-select"
            className="block text-xs font-medium text-[var(--text-secondary)]"
          >
            Replay Mode
          </label>
          <select
            id="replay-mode-select"
            value={mode}
            onChange={(e) => setMode(e.target.value as "full_structured" | "metadata_only")}
            className="h-8 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 text-xs text-[var(--text-primary)]"
          >
            <option value="full_structured">Full structured (recorded payloads)</option>
            <option value="metadata_only">Metadata only</option>
          </select>
        </div>

        <Button
          size="sm"
          variant="primary"
          disabled={replayMutation.isPending}
          onClick={() => void handleRunReplay()}
        >
          <PlayCircle className="h-3.5 w-3.5" aria-hidden="true" />
          {replayMutation.isPending ? "Verifying…" : "Verify Replay"}
        </Button>
      </div>

      {errorMsg ? (
        <Notice tone="danger" title="Replay request failed">
          {errorMsg}
        </Notice>
      ) : null}

      {!report ? (
        <EmptyState
          title="No replay report run yet"
          description="Click Verify Replay to independently project persisted events and confirm zero live side effects."
        />
      ) : (
        <section
          aria-label="Replay verification report"
          className="space-y-4 rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5"
        >
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <History className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                  {report.workflow_name} v{report.workflow_version}
                </h3>
                <StatusBadge
                  label={getReplayStatusMeta(report.verification_status).label}
                  tone={getReplayStatusMeta(report.verification_status).tone}
                />
              </div>
              <div className="flex flex-wrap items-center gap-3 text-xs text-[var(--text-secondary)]">
                <CodeId value={report.run_id} label="run ID" />
                <span>Mode: {report.mode}</span>
                {elapsedMs !== null ? <span>Client round-trip: {elapsedMs} ms</span> : null}
              </div>
            </div>

            <div
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${
                report.state_matches
                  ? "border-[var(--status-success-border)] bg-[var(--status-success-bg)] text-[var(--status-success-fg)]"
                  : "border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)]"
              }`}
            >
              <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
              State matches: {report.state_matches ? "Yes" : "No"}
            </div>
          </div>

          <dl className="grid gap-3 text-xs sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <dt className="text-[var(--text-muted)]">Events Processed</dt>
              <dd className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                {report.events_processed}
              </dd>
            </div>
            <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <dt className="text-[var(--text-muted)]">Recorded Models</dt>
              <dd className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                {report.recorded_model_calls}
              </dd>
            </div>
            <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <dt className="text-[var(--text-muted)]">Recorded Tools</dt>
              <dd className="mt-0.5 font-mono text-sm font-semibold text-[var(--text-primary)]">
                {report.recorded_tool_calls}
              </dd>
            </div>
            <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <dt className="text-[var(--text-muted)]">Live Model Calls</dt>
              <dd
                data-testid="replay-live-model-calls"
                className={`mt-0.5 font-mono text-sm font-semibold ${
                  report.live_model_calls === 0
                    ? "text-[var(--status-success-fg)]"
                    : "text-[var(--status-danger-fg)]"
                }`}
              >
                {report.live_model_calls}
              </dd>
            </div>
            <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <dt className="text-[var(--text-muted)]">Live Tool Calls</dt>
              <dd
                data-testid="replay-live-tool-calls"
                className={`mt-0.5 font-mono text-sm font-semibold ${
                  report.live_tool_calls === 0
                    ? "text-[var(--status-success-fg)]"
                    : "text-[var(--status-danger-fg)]"
                }`}
              >
                {report.live_tool_calls}
              </dd>
            </div>
            <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
              <dt className="text-[var(--text-muted)]">MCP Connections</dt>
              <dd
                data-testid="replay-mcp-connections"
                className={`mt-0.5 font-mono text-sm font-semibold ${
                  report.mcp_connections === 0
                    ? "text-[var(--status-success-fg)]"
                    : "text-[var(--status-danger-fg)]"
                }`}
              >
                {report.mcp_connections}
              </dd>
            </div>
          </dl>

          {report.missing_records.length > 0 ? (
            <Notice tone="warning" title={`Missing records (${report.missing_records.length})`}>
              <ul className="list-disc space-y-0.5 pl-4 font-mono text-[11px]">
                {report.missing_records.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </Notice>
          ) : null}

          {report.inconsistencies.length > 0 ? (
            <Notice tone="danger" title={`Inconsistencies (${report.inconsistencies.length})`}>
              <ul className="list-disc space-y-0.5 pl-4 font-mono text-[11px]">
                {report.inconsistencies.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </Notice>
          ) : null}
        </section>
      )}
    </div>
  );
}
