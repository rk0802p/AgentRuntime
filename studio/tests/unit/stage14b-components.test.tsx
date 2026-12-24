import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SafeJsonInspector } from "@/components/ui/SafeJsonInspector";
import { StepInspectorPanel } from "@/features/runs/inspector/StepInspectorPanel";
import { getEventCategory, getStepStatusMeta } from "@/lib/formatting/format";

describe("Stage 14B formatting & safety", () => {
  it("never renders unknown step statuses as success", () => {
    const meta = getStepStatusMeta("future_state_xyz");
    expect(meta.isUnknown).toBe(true);
    expect(meta.tone).toBe("neutral");
    expect(meta.label).toContain("future_state_xyz");
  });

  it("distinguishes unknown_outcome from failed", () => {
    expect(getStepStatusMeta("unknown_outcome").tone).toBe("reconcile");
    expect(getStepStatusMeta("failed").tone).toBe("danger");
    expect(getStepStatusMeta("skipped").tone).toBe("neutral");
  });

  it("categorizes real EventType prefixes accurately", () => {
    expect(getEventCategory("run.completed")).toBe("run");
    expect(getEventCategory("recovery.step_retained")).toBe("recovery");
    expect(getEventCategory("recovery.reconciliation_completed")).toBe("reconciliation");
    expect(getEventCategory("approval.requested")).toBe("approval");
    expect(getEventCategory("retry.scheduled")).toBe("retry");
  });

  it("renders untrusted HTML/script strings strictly as inert text in SafeJsonInspector", () => {
    const xss = '<script>alert("xss")</script><img src=x onerror=alert(1)>';
    const { container } = render(
      <SafeJsonInspector
        value={{ payload: xss, secret: "[REDACTED]", nested: { ok: true } }}
        label="Test payload"
      />,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/<script>alert\("xss"\)<\/script>/)).toBeInTheDocument();
    expect(screen.getByText("[REDACTED]")).toBeInTheDocument();
  });

  it("preserves multiple attempts and shows reconciliation notice for unknown_outcome", () => {
    render(
      <StepInspectorPanel
        stepDef={null}
        runtimeStep={{
          step_id: "charge_card",
          step_run_id: "sr_1",
          logical_operation_id: "op_1",
          status: "unknown_outcome",
          attempt_count: 2,
          depends_on: [],
          output: null,
          error_code: "TIMEOUT",
          error_message: "Ambiguous network timeout",
        }}
        attempts={[
          {
            attempt_id: "att_1",
            step_run_id: "sr_1",
            step_id: "charge_card",
            logical_operation_id: "op_1",
            attempt_number: 1,
            status: "failed",
            started_at: "2026-12-24T10:00:00Z",
            finished_at: "2026-12-24T10:00:01Z",
            error_code: "TRANSIENT",
            error_message: "503",
          },
          {
            attempt_id: "att_2",
            step_run_id: "sr_1",
            step_id: "charge_card",
            logical_operation_id: "op_1",
            attempt_number: 2,
            status: "unknown_outcome",
            started_at: "2026-12-24T10:00:02Z",
            finished_at: null,
            error_code: "TIMEOUT",
            error_message: "Timeout after dispatch",
          },
        ]}
        selectedAttemptId={null}
        onSelectAttempt={vi.fn()}
      />,
    );

    expect(screen.getByText(/reconciliation required/i)).toBeInTheDocument();
    expect(screen.getByText("Attempt #1")).toBeInTheDocument();
    expect(screen.getByText("Attempt #2")).toBeInTheDocument();
  });
});
