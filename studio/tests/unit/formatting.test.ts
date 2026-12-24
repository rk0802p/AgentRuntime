import { describe, expect, it } from "vitest";
import {
  formatDuration,
  formatPercent,
  formatTimestamp,
  getRunStatusMeta,
  shortenId,
} from "@/lib/formatting/format";

describe("getRunStatusMeta", () => {
  it("maps all backend RunStatus enum values distinctly", () => {
    expect(getRunStatusMeta("succeeded")).toMatchObject({
      label: "Succeeded",
      tone: "success",
      isActive: false,
    });
    expect(getRunStatusMeta("failed")).toMatchObject({
      label: "Failed",
      tone: "danger",
      isActive: false,
    });
    expect(getRunStatusMeta("cancelled")).toMatchObject({
      label: "Cancelled",
      tone: "neutral",
      isActive: false,
    });
    expect(getRunStatusMeta("pending")).toMatchObject({
      label: "Pending",
      tone: "neutral",
      isActive: true,
    });
    expect(getRunStatusMeta("running")).toMatchObject({
      label: "Running",
      tone: "info",
      isActive: true,
    });
    expect(getRunStatusMeta("waiting_approval")).toMatchObject({
      label: "Waiting Approval",
      tone: "warning",
      isActive: true,
    });
    expect(getRunStatusMeta("waiting_retry")).toMatchObject({
      label: "Waiting Retry",
      tone: "warning",
      isActive: true,
    });
    expect(getRunStatusMeta("waiting_reconciliation")).toMatchObject({
      label: "Waiting Reconciliation",
      tone: "reconcile",
      isActive: true,
    });
    expect(getRunStatusMeta("cancelling")).toMatchObject({
      label: "Cancelling",
      tone: "warning",
      isActive: true,
    });
  });

  it("never renders unknown future status as success", () => {
    const meta = getRunStatusMeta("paused_external");
    expect(meta.isUnknown).toBe(true);
    expect(meta.tone).not.toBe("success");
    expect(meta.label).toContain("paused_external");
  });
});

describe("formatDuration", () => {
  it("never fabricates duration for incomplete runs", () => {
    expect(formatDuration(null, null)).toBe("—");
    expect(formatDuration("2026-01-01T00:00:00Z", null)).toBe("—");
    expect(formatDuration(null, "2026-01-01T00:00:05Z")).toBe("—");
  });

  it("returns em dash when finished_at precedes started_at", () => {
    expect(formatDuration("2026-01-01T00:00:10Z", "2026-01-01T00:00:05Z")).toBe("—");
  });

  it("formats milliseconds, seconds, and minutes cleanly", () => {
    expect(formatDuration("2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.340Z")).toBe("340 ms");
    expect(formatDuration("2026-01-01T00:00:00.000Z", "2026-01-01T00:00:02.500Z")).toBe("2.50 s");
    expect(formatDuration("2026-01-01T00:00:00.000Z", "2026-01-01T00:02:05.000Z")).toBe("2m 5s");
  });
});

describe("formatTimestamp & formatPercent & shortenId", () => {
  it("handles missing and valid timestamps", () => {
    expect(formatTimestamp(null)).toBe("—");
    expect(formatTimestamp("2026-01-01T12:30:45Z")).toContain("2026");
  });

  it("formats completion rate ratios safely", () => {
    expect(formatPercent(null)).toBe("—");
    expect(formatPercent(0.875)).toBe("87.5%");
    expect(formatPercent(0)).toBe("0.0%");
  });

  it("shortens long IDs while leaving short IDs untouched", () => {
    expect(shortenId("short")).toBe("short");
    expect(shortenId("run_0123456789abcdef0123456789")).toBe("run_0123…6789");
  });
});
