import { useMemo, useState, type ChangeEvent } from "react";
import { AlertCircle, Link2, Upload, X } from "lucide-react";
import type { OtelSpanRecord, RunTraceResponse } from "@/types/api";
import { parseOtelSpansJsonl } from "@/lib/api/validators";
import { formatDurationMs, formatTimestamp } from "@/lib/formatting/format";
import { CodeId } from "@/components/ui/CodeId";
import { SafeJsonInspector } from "@/components/ui/SafeJsonInspector";
import { EmptyState, Notice } from "@/components/ui/States";
import { buildTraceWaterfall } from "./traceWaterfall";

interface TraceExplorerPanelProps {
  trace: RunTraceResponse | null | undefined;
  isLoading: boolean;
  onSelectStep?: (stepId: string) => void;
}

export function TraceExplorerPanel({ trace, isLoading, onSelectStep }: TraceExplorerPanelProps) {
  const [importedSpans, setImportedSpans] = useState<OtelSpanRecord[]>([]);
  const [importError, setImportError] = useState<string | null>(null);
  const [importMeta, setImportMeta] = useState<{ fileName: string; invalidLines: number } | null>(
    null,
  );
  const [selectedTraceId, setSelectedTraceId] = useState<string>("");
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null);
  const [showUnassociated, setShowUnassociated] = useState(false);

  const traceIds = useMemo(() => {
    const ids = new Set<string>();
    for (const seg of trace?.trace_segments ?? []) {
      ids.add(seg.trace_id);
    }
    for (const span of importedSpans) {
      ids.add(span.trace_id);
    }
    return Array.from(ids);
  }, [importedSpans, trace]);

  const activeTraceId = selectedTraceId || traceIds[0] || "";

  const knownTraceIds = useMemo(
    () => new Set((trace?.trace_segments ?? []).map((seg) => seg.trace_id)),
    [trace?.trace_segments],
  );

  const unrelatedTraceWarning =
    importedSpans.length > 0 &&
    activeTraceId.length > 0 &&
    knownTraceIds.size > 0 &&
    !knownTraceIds.has(activeTraceId);

  const waterfall = useMemo(
    () => buildTraceWaterfall(importedSpans, activeTraceId || undefined),
    [activeTraceId, importedSpans],
  );

  const selectedRow = useMemo(
    () => waterfall.rows.find((r) => r.span.span_id === selectedSpanId) ?? null,
    [selectedSpanId, waterfall.rows],
  );

  async function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;

    setImportError(null);
    if (file.size > 10 * 1024 * 1024) {
      setImportError("Trace export file exceeds the 10 MB browser inspection limit.");
      return;
    }

    try {
      const text = await file.text();
      const { spans, invalidLines } = parseOtelSpansJsonl(text);
      if (spans.length === 0) {
        setImportError(
          `No valid OpenTelemetry spans found in "${file.name}" (${invalidLines} invalid line(s)).`,
        );
        return;
      }
      setImportedSpans(spans);
      setImportMeta({ fileName: file.name, invalidLines });
      setSelectedSpanId(null);
      setShowUnassociated(false);
      const firstMatch = trace?.trace_segments.find((seg) =>
        spans.some((s) => s.trace_id === seg.trace_id),
      );
      setSelectedTraceId(firstMatch?.trace_id ?? spans[0]?.trace_id ?? "");
    } catch {
      setImportError(`Unable to read "${file.name}".`);
    }
  }

  function clearImported() {
    setImportedSpans([]);
    setImportMeta(null);
    setImportError(null);
    setSelectedSpanId(null);
    setSelectedTraceId("");
    setShowUnassociated(false);
  }

  if (isLoading) {
    return (
      <div className="rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 text-sm text-[var(--text-secondary)]">
        Loading trace correlation records…
      </div>
    );
  }

  const segments = trace?.trace_segments ?? [];

  return (
    <div className="space-y-5">
      <Notice tone="info" title="Events vs OpenTelemetry traces">
        Execution events are durable state records stored in SQLite. Trace spans are observability
        telemetry written out-of-band by <code className="font-mono">LocalJsonSpanExporter</code>.
        Missing or incomplete telemetry does not mean the workflow run failed.
      </Notice>

      {unrelatedTraceWarning ? (
        <Notice tone="warning" title="Imported trace excluded from this run's waterfall">
          Trace <code className="font-mono">{activeTraceId}</code> is not listed in this run&apos;s
          persisted trace segments. To prevent misleading attribution, it is excluded from the
          run-specific waterfall unless you explicitly inspect it as unassociated imported data.
        </Notice>
      ) : null}

      {/* Persisted trace segments from GET /api/v1/runs/{run_id}/trace */}
      <section className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">
            Persisted trace segments ({segments.length})
          </h3>
          {trace?.correlation_id ? (
            <span className="flex items-center gap-1.5 text-xs text-[var(--text-secondary)]">
              <span className="text-[var(--text-muted)]">Correlation ID</span>
              <CodeId value={trace.correlation_id} label="correlation ID" />
            </span>
          ) : null}
        </div>

        {segments.length === 0 ? (
          <EmptyState
            title="No persisted trace segments for this run"
            description="This run was recorded without OpenTelemetry trace segments. You can still inspect authoritative execution events and attempt history."
          />
        ) : (
          <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <table className="min-w-full divide-y divide-[var(--border-subtle)] text-left text-xs">
              <thead className="bg-[var(--bg-surface-muted)] font-medium text-[var(--text-secondary)]">
                <tr>
                  <th className="px-4 py-2">Segment</th>
                  <th className="px-4 py-2">Kind</th>
                  <th className="px-4 py-2">Trace ID</th>
                  <th className="px-4 py-2">Root Span ID</th>
                  <th className="px-4 py-2">Policy</th>
                  <th className="px-4 py-2">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {segments.map((seg) => (
                  <tr key={seg.segment_id} className="hover:bg-[var(--bg-canvas)]">
                    <td className="px-4 py-2 font-mono font-semibold text-[var(--text-primary)]">
                      #{seg.segment_index}
                    </td>
                    <td className="px-4 py-2">
                      {seg.is_resumed ? (
                        <span className="inline-flex items-center gap-1 rounded-full bg-[var(--status-reconcile-bg)] px-2 py-0.5 font-medium text-[var(--status-reconcile-fg)]">
                          <Link2 className="h-3 w-3" aria-hidden="true" />
                          Resumed / linked
                        </span>
                      ) : (
                        <span className="rounded-full bg-[var(--status-info-bg)] px-2 py-0.5 font-medium text-[var(--status-info-fg)]">
                          Initial segment
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-2">
                      <CodeId value={seg.trace_id} head={10} tail={6} label="trace ID" />
                    </td>
                    <td className="px-4 py-2">
                      <CodeId value={seg.root_span_id} head={8} tail={4} label="root span ID" />
                    </td>
                    <td className="px-4 py-2 font-mono text-[var(--text-secondary)]">
                      {seg.recording_policy}
                    </td>
                    <td className="whitespace-nowrap px-4 py-2 font-mono text-[var(--text-secondary)]">
                      {formatTimestamp(seg.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Optional client-side JSONL span waterfall */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">
              OpenTelemetry span waterfall
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              Load a redacted <code className="font-mono">.jsonl</code> export generated by{" "}
              <code className="font-mono">LocalJsonSpanExporter</code> directly in browser memory
              (never uploads or reads server filesystem paths).
            </p>
          </div>
          <div className="flex items-center gap-2">
            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-[var(--radius-sm)] border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-muted)]">
              <Upload className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Load spans (.jsonl)</span>
              <input
                type="file"
                accept=".jsonl,.json,.txt"
                onChange={(e) => void handleFileChange(e)}
                className="sr-only"
              />
            </label>
            {importMeta ? (
              <button
                type="button"
                onClick={clearImported}
                className="inline-flex items-center gap-1 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] px-2.5 py-1.5 text-xs text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)]"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
                Clear
              </button>
            ) : null}
          </div>
        </div>

        {importError ? (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-[var(--radius-md)] border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3 py-2 text-xs text-[var(--status-danger-fg)]"
          >
            <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{importError}</span>
          </div>
        ) : null}

        {importedSpans.length === 0 ? (
          <EmptyState
            title="No span export loaded"
            description="The REST API returns trace segment correlations only. To inspect individual span timing and nesting, load a redacted JSONL span export file locally."
          />
        ) : unrelatedTraceWarning && !showUnassociated ? (
          <div className="space-y-3 rounded-[var(--radius-lg)] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] p-4 text-xs text-[var(--status-warning-fg)]">
            <p className="font-medium">
              Unassociated imported trace isolated ({waterfall.rows.length} span
              {waterfall.rows.length === 1 ? "" : "s"} in{" "}
              <code className="font-mono">{activeTraceId}</code>).
            </p>
            <p>
              This file&apos;s trace ID does not match any persisted segment recorded for this run.
              It is not displayed as part of this run&apos;s execution waterfall.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setShowUnassociated(true)}
                className="rounded-[var(--radius-sm)] border border-[var(--status-warning-border)] bg-[var(--bg-surface)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-muted)]"
              >
                Inspect as unassociated trace
              </button>
              <button
                type="button"
                onClick={clearImported}
                className="rounded-[var(--radius-sm)] border border-transparent px-2.5 py-1 text-xs font-medium underline hover:opacity-80"
              >
                Discard imported file
              </button>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <span className="font-medium text-[var(--text-primary)]">
                  {importMeta?.fileName}
                </span>
                <span className="text-[var(--text-muted)]">
                  {waterfall.rows.length} spans · total{" "}
                  <strong className="font-mono text-[var(--text-primary)]">
                    {formatDurationMs(waterfall.totalDurationMs)}
                  </strong>
                </span>
                {waterfall.orphanCount > 0 ? (
                  <span className="rounded bg-[var(--status-warning-bg)] px-1.5 py-0.5 text-[var(--status-warning-fg)]">
                    {waterfall.orphanCount} orphan span{waterfall.orphanCount === 1 ? "" : "s"}
                  </span>
                ) : null}
                {waterfall.linkedSpanCount > 0 ? (
                  <span className="rounded bg-[var(--status-reconcile-bg)] px-1.5 py-0.5 text-[var(--status-reconcile-fg)]">
                    {waterfall.linkedSpanCount} linked span
                    {waterfall.linkedSpanCount === 1 ? "" : "s"}
                  </span>
                ) : null}
                {importMeta && importMeta.invalidLines > 0 ? (
                  <span className="text-[var(--status-warning-fg)]">
                    {importMeta.invalidLines} skipped invalid line(s)
                  </span>
                ) : null}
              </div>
              {traceIds.length > 1 ? (
                <select
                  aria-label="Select trace ID"
                  value={activeTraceId}
                  onChange={(e) => {
                    setSelectedTraceId(e.target.value);
                    setSelectedSpanId(null);
                    setShowUnassociated(false);
                  }}
                  className="rounded border border-[var(--border-strong)] bg-[var(--bg-surface)] px-2 py-1 font-mono text-[11px]"
                >
                  {traceIds.map((id) => (
                    <option key={id} value={id}>
                      {id.slice(0, 12)}…
                    </option>
                  ))}
                </select>
              ) : null}
            </div>

            <div className="overflow-x-auto rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
              <div className="min-w-[680px]">
                <div className="grid grid-cols-[260px_1fr_92px] border-b border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-3 py-2 text-[11px] font-medium text-[var(--text-secondary)]">
                  <span>Span</span>
                  <span>Relative Timeline (0 → {formatDurationMs(waterfall.totalDurationMs)})</span>
                  <span className="text-right">Duration</span>
                </div>
                <div className="divide-y divide-[var(--border-subtle)]">
                  {waterfall.rows.map((row) => {
                    const isSelected = selectedSpanId === row.span.span_id;
                    const barColor =
                      row.span.status === "ERROR"
                        ? "bg-[var(--status-danger-fg)]"
                        : row.span.links.length > 0
                          ? "bg-[var(--status-reconcile-fg)]"
                          : row.span.status === "OK"
                            ? "bg-[var(--status-success-fg)]"
                            : "bg-[var(--accent)]";
                    return (
                      <button
                        key={row.span.span_id}
                        type="button"
                        onClick={() => setSelectedSpanId(isSelected ? null : row.span.span_id)}
                        className={`grid w-full grid-cols-[260px_1fr_92px] items-center gap-2 px-3 py-2 text-left text-xs transition-colors ${
                          isSelected ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--bg-canvas)]"
                        }`}
                      >
                        <div
                          className="flex min-w-0 items-center gap-1.5"
                          style={{ paddingLeft: `${Math.min(row.depth, 6) * 14}px` }}
                        >
                          <span className="truncate font-mono text-[11px] font-medium text-[var(--text-primary)]">
                            {row.span.name}
                          </span>
                          {row.isOrphan ? (
                            <span
                              className="shrink-0 rounded bg-[var(--status-warning-bg)] px-1 text-[9px] text-[var(--status-warning-fg)]"
                              title="Parent span not present in loaded trace"
                            >
                              orphan
                            </span>
                          ) : null}
                          {row.span.links.length > 0 ? (
                            <Link2
                              className="h-3 w-3 shrink-0 text-[var(--status-reconcile-fg)]"
                              aria-label="Has span links"
                            />
                          ) : null}
                        </div>

                        <div className="relative h-5 rounded bg-[var(--bg-surface-muted)]">
                          {row.hasValidTiming ? (
                            <div
                              className={`absolute top-1 h-3 rounded-sm ${barColor}`}
                              style={{
                                left: `${row.leftPercent}%`,
                                width: `${row.widthPercent}%`,
                              }}
                              title={`Offset ${formatDurationMs(row.offsetMs)} · Duration ${formatDurationMs(row.durationMs)}`}
                            />
                          ) : (
                            <span className="px-2 text-[10px] italic text-[var(--status-warning-fg)]">
                              {row.timingIssue ?? "Timing unavailable"}
                            </span>
                          )}
                        </div>

                        <span className="text-right font-mono text-[11px] text-[var(--text-secondary)]">
                          {formatDurationMs(row.durationMs)}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>

            {selectedRow ? (
              <div className="space-y-3 rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <h4 className="font-mono text-sm font-semibold text-[var(--text-primary)]">
                      {selectedRow.span.name}
                    </h4>
                    <p className="mt-0.5 text-[var(--text-secondary)]">
                      Status: <strong className="font-mono">{selectedRow.span.status}</strong>
                      {selectedRow.span.status_description
                        ? ` — ${selectedRow.span.status_description}`
                        : ""}
                    </p>
                  </div>
                  {selectedRow.stepId && onSelectStep ? (
                    <button
                      type="button"
                      onClick={() => onSelectStep(selectedRow.stepId as string)}
                      className="rounded-[var(--radius-sm)] border border-[var(--accent-border)] bg-[var(--accent-soft)] px-2.5 py-1 text-xs font-medium text-[var(--accent)] hover:underline"
                    >
                      Inspect step {selectedRow.stepId}
                    </button>
                  ) : null}
                </div>

                <dl className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                  <div>
                    <dt className="text-[var(--text-muted)]">Span ID</dt>
                    <dd className="mt-0.5">
                      <CodeId value={selectedRow.span.span_id} shorten={false} label="span ID" />
                    </dd>
                  </div>
                  <div>
                    <dt className="text-[var(--text-muted)]">Parent Span ID</dt>
                    <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                      {selectedRow.span.parent_span_id ?? "Root (none)"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-[var(--text-muted)]">Offset / Duration</dt>
                    <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                      +{formatDurationMs(selectedRow.offsetMs)} /{" "}
                      {formatDurationMs(selectedRow.durationMs)}
                    </dd>
                  </div>
                </dl>

                {selectedRow.span.links.length > 0 ? (
                  <div>
                    <h5 className="mb-1 font-medium text-[var(--text-secondary)]">
                      Span links (not parent-child relationships)
                    </h5>
                    <ul className="space-y-1 font-mono text-[11px] text-[var(--status-reconcile-fg)]">
                      {selectedRow.span.links.map((link, idx) => (
                        <li key={idx}>
                          trace={link.trace_id} · span={link.span_id}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <SafeJsonInspector
                  value={selectedRow.span.attributes}
                  label="Span attributes (redacted)"
                />
              </div>
            ) : null}
          </div>
        )}
      </section>
    </div>
  );
}
