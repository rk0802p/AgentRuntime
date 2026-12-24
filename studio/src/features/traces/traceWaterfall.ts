import type { OtelSpanRecord } from "@/types/api";

export interface WaterfallSpanRow {
  span: OtelSpanRecord;
  depth: number;
  isOrphan: boolean;
  hasValidTiming: boolean;
  timingIssue: string | null;
  offsetMs: number | null;
  durationMs: number | null;
  widthPercent: number;
  leftPercent: number;
  stepId: string | null;
  attemptId: string | null;
}

export interface WaterfallModel {
  traceId: string;
  rows: WaterfallSpanRow[];
  totalDurationMs: number | null;
  rootCount: number;
  orphanCount: number;
  invalidTimingCount: number;
  linkedSpanCount: number;
}

function parseBigIntNs(raw: string): bigint | null {
  if (!raw || !/^\d+$/.test(raw)) {
    return null;
  }
  try {
    return BigInt(raw);
  } catch {
    return null;
  }
}

function extractStringAttr(attrs: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const val = attrs[key];
    if (typeof val === "string" && val.trim().length > 0) {
      return val;
    }
  }
  return null;
}

/**
 * Build a precision-safe timing waterfall from OpenTelemetry span records.
 *
 * Uses BigInt subtraction from the trace's minimum valid start_time_ns before
 * converting to floating-point milliseconds so 19-digit Unix epoch nanosecond
 * timestamps never suffer IEEE-754 precision loss.
 *
 * Parent-child relationships come strictly from parent_span_id matching an
 * existing span in the same trace. Missing parents become orphan roots rather
 * than being attached arbitrarily. Span links are counted separately.
 */
export function buildTraceWaterfall(spans: OtelSpanRecord[], traceId?: string): WaterfallModel {
  const scoped = traceId ? spans.filter((s) => s.trace_id === traceId) : spans;
  const resolvedTraceId = traceId ?? scoped[0]?.trace_id ?? "";

  if (scoped.length === 0) {
    return {
      traceId: resolvedTraceId,
      rows: [],
      totalDurationMs: null,
      rootCount: 0,
      orphanCount: 0,
      invalidTimingCount: 0,
      linkedSpanCount: 0,
    };
  }

  const bySpanId = new Map<string, OtelSpanRecord>();
  for (const span of scoped) {
    bySpanId.set(span.span_id, span);
  }

  const timingMap = new Map<
    string,
    { startNs: bigint | null; endNs: bigint | null; issue: string | null }
  >();
  let minStartNs: bigint | null = null;
  let maxEndNs: bigint | null = null;
  let invalidTimingCount = 0;

  for (const span of scoped) {
    const startNs = parseBigIntNs(span.start_time_ns);
    const endNs = parseBigIntNs(span.end_time_ns);
    let issue: string | null = null;

    if (startNs === null) {
      issue = "Missing start timestamp";
      invalidTimingCount += 1;
    } else if (endNs === null) {
      issue = "Missing end timestamp (incomplete span)";
      invalidTimingCount += 1;
    } else if (endNs < startNs) {
      issue = "Invalid interval (end < start)";
      invalidTimingCount += 1;
    } else {
      if (minStartNs === null || startNs < minStartNs) {
        minStartNs = startNs;
      }
      if (maxEndNs === null || endNs > maxEndNs) {
        maxEndNs = endNs;
      }
    }
    timingMap.set(span.span_id, { startNs, endNs, issue });
  }

  const totalSpanNs =
    minStartNs !== null && maxEndNs !== null && maxEndNs >= minStartNs
      ? maxEndNs - minStartNs
      : null;
  const totalDurationMs = totalSpanNs !== null ? Number(totalSpanNs) / 1_000_000 : null;

  // Build parent -> children map strictly from real parent_span_id matches.
  const childrenMap = new Map<string, OtelSpanRecord[]>();
  const roots: Array<{ span: OtelSpanRecord; isOrphan: boolean }> = [];

  for (const span of scoped) {
    if (!span.parent_span_id) {
      roots.push({ span, isOrphan: false });
      continue;
    }
    if (bySpanId.has(span.parent_span_id) && span.parent_span_id !== span.span_id) {
      const bucket = childrenMap.get(span.parent_span_id);
      if (bucket) {
        bucket.push(span);
      } else {
        childrenMap.set(span.parent_span_id, [span]);
      }
    } else {
      // Missing parent: surface explicitly as orphan root instead of inventing attachment.
      roots.push({ span, isOrphan: true });
    }
  }

  const sortByStart = (a: OtelSpanRecord, b: OtelSpanRecord): number => {
    const ta = timingMap.get(a.span_id)?.startNs ?? null;
    const tb = timingMap.get(b.span_id)?.startNs ?? null;
    if (ta !== null && tb !== null && ta !== tb) {
      return ta < tb ? -1 : 1;
    }
    if (ta !== null && tb === null) return -1;
    if (ta === null && tb !== null) return 1;
    return a.name.localeCompare(b.name);
  };

  roots.sort((a, b) => sortByStart(a.span, b.span));
  for (const list of childrenMap.values()) {
    list.sort(sortByStart);
  }

  const rows: WaterfallSpanRow[] = [];
  const visited = new Set<string>();
  let linkedSpanCount = 0;

  function visit(span: OtelSpanRecord, depth: number, isOrphan: boolean) {
    if (visited.has(span.span_id)) return;
    visited.add(span.span_id);

    if (span.links.length > 0) {
      linkedSpanCount += 1;
    }

    const timing = timingMap.get(span.span_id) ?? {
      startNs: null,
      endNs: null,
      issue: "Missing timing",
    };
    const hasValidTiming =
      timing.issue === null && timing.startNs !== null && timing.endNs !== null;

    let offsetMs: number | null = null;
    let durationMs: number | null = null;
    let leftPercent = 0;
    let widthPercent = 0;

    if (hasValidTiming && timing.startNs !== null && timing.endNs !== null && minStartNs !== null) {
      offsetMs = Number(timing.startNs - minStartNs) / 1_000_000;
      durationMs = Number(timing.endNs - timing.startNs) / 1_000_000;

      if (totalDurationMs !== null && totalDurationMs > 0) {
        leftPercent = Math.min(100, Math.max(0, (offsetMs / totalDurationMs) * 100));
        widthPercent = Math.min(
          100 - leftPercent,
          Math.max(durationMs > 0 ? 1.2 : 0.4, (durationMs / totalDurationMs) * 100),
        );
      } else {
        leftPercent = 0;
        widthPercent = 1.2;
      }
    }

    rows.push({
      span,
      depth,
      isOrphan,
      hasValidTiming,
      timingIssue: timing.issue,
      offsetMs,
      durationMs,
      leftPercent,
      widthPercent,
      stepId: extractStringAttr(span.attributes, ["agentruntime.step_id", "step_id"]),
      attemptId: extractStringAttr(span.attributes, ["agentruntime.attempt_id", "attempt_id"]),
    });

    for (const child of childrenMap.get(span.span_id) ?? []) {
      visit(child, depth + 1, false);
    }
  }

  for (const r of roots) {
    visit(r.span, 0, r.isOrphan);
  }

  // Catch any unvisited nodes (e.g., pathological parent cycle in malformed export).
  for (const span of scoped) {
    if (!visited.has(span.span_id)) {
      visit(span, 0, true);
    }
  }

  return {
    traceId: resolvedTraceId,
    rows,
    totalDurationMs,
    rootCount: roots.filter((r) => !r.isOrphan).length,
    orphanCount: roots.filter((r) => r.isOrphan).length,
    invalidTimingCount,
    linkedSpanCount,
  };
}
