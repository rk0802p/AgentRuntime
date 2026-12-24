import { describe, expect, it } from "vitest";
import { parseOtelSpansJsonl } from "@/lib/api/validators";
import { buildTraceWaterfall } from "@/features/traces/traceWaterfall";
import type { OtelSpanRecord } from "@/types/api";

function makeSpan(
  overrides: Partial<OtelSpanRecord> & { span_id: string; name: string },
): OtelSpanRecord {
  return {
    trace_id: "a".repeat(32),
    parent_span_id: null,
    start_time_ns: "1735000000000000000",
    end_time_ns: "1735000000100000000",
    duration_ms: 100,
    status: "OK",
    status_description: null,
    attributes: {},
    links: [],
    ...overrides,
  };
}

describe("parseOtelSpansJsonl & buildTraceWaterfall", () => {
  it("preserves 19-digit Unix epoch nanosecond precision without float64 loss", () => {
    const line1 =
      '{"trace_id":"' +
      "a".repeat(32) +
      '","span_id":"s1","parent_span_id":null,"name":"root","start_time_ns":1735000000000000123,"end_time_ns":1735000000000005123,"status":"OK","attributes":{},"links":[]}';
    const parsed = parseOtelSpansJsonl(`${line1}\nnot-json\n`);
    expect(parsed.invalidLines).toBe(1);
    expect(parsed.spans).toHaveLength(1);
    expect(parsed.spans[0]?.start_time_ns).toBe("1735000000000000123");
    expect(parsed.spans[0]?.end_time_ns).toBe("1735000000000005123");

    const wf = buildTraceWaterfall(parsed.spans);
    expect(wf.totalDurationMs).toBeCloseTo(0.005, 6);
    expect(wf.rows[0]?.durationMs).toBeCloseTo(0.005, 6);
  });

  it("models parent-child nesting, orphan spans, concurrent siblings, and links separately", () => {
    const spans = [
      makeSpan({
        span_id: "root",
        name: "agentruntime.run",
        start_time_ns: "1735000000000000000",
        end_time_ns: "1735000000500000000",
        links: [{ trace_id: "b".repeat(32), span_id: "prev" }],
      }),
      makeSpan({
        span_id: "child_a",
        parent_span_id: "root",
        name: "agentruntime.step.a",
        start_time_ns: "1735000000050000000",
        end_time_ns: "1735000000300000000",
        attributes: { "agentruntime.step_id": "step_a" },
      }),
      makeSpan({
        span_id: "child_b",
        parent_span_id: "root",
        name: "agentruntime.step.b",
        start_time_ns: "1735000000050000000",
        end_time_ns: "1735000000250000000",
      }),
      makeSpan({
        span_id: "orphan",
        parent_span_id: "missing_parent",
        name: "orphan.span",
        start_time_ns: "1735000000400000000",
        end_time_ns: "1735000000450000000",
      }),
    ];

    const wf = buildTraceWaterfall(spans);
    expect(wf.rootCount).toBe(1);
    expect(wf.orphanCount).toBe(1);
    expect(wf.linkedSpanCount).toBe(1);

    const rowA = wf.rows.find((r) => r.span.span_id === "child_a");
    const rowB = wf.rows.find((r) => r.span.span_id === "child_b");
    const rowOrphan = wf.rows.find((r) => r.span.span_id === "orphan");

    expect(rowA?.depth).toBe(1);
    expect(rowA?.stepId).toBe("step_a");
    expect(rowB?.depth).toBe(1);
    expect(rowA?.leftPercent).toBeCloseTo(rowB?.leftPercent ?? -1, 4);
    expect(rowOrphan?.isOrphan).toBe(true);
    expect(rowOrphan?.depth).toBe(0);
  });

  it("flags invalid timing intervals instead of normalizing them", () => {
    const spans = [
      makeSpan({
        span_id: "bad_interval",
        name: "bad",
        start_time_ns: "1735000000500000000",
        end_time_ns: "1735000000100000000",
      }),
      makeSpan({
        span_id: "missing_end",
        name: "incomplete",
        start_time_ns: "1735000000100000000",
        end_time_ns: "",
      }),
    ];

    const wf = buildTraceWaterfall(spans);
    expect(wf.invalidTimingCount).toBe(2);
    expect(wf.rows.every((r) => !r.hasValidTiming)).toBe(true);
    expect(wf.rows.find((r) => r.span.span_id === "bad_interval")?.timingIssue).toContain(
      "end < start",
    );
  });
});
