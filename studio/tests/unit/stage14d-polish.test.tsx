import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { TraceExplorerPanel } from "@/features/traces/TraceExplorerPanel";
import type { RunTraceResponse } from "@/types/api";

describe("Stage 14D polish & isolation", () => {
  it("excludes unrelated imported JSONL traces from the run-specific waterfall until explicit opt-in", async () => {
    const user = userEvent.setup();
    const trace: RunTraceResponse = {
      run_id: "run-123",
      correlation_id: "corr-123",
      workflow_name: "demo_wf",
      workflow_version: "1.0.0",
      status: "succeeded",
      event_count: 5,
      trace_segments: [
        {
          segment_id: "seg-1",
          run_id: "run-123",
          segment_index: 0,
          trace_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          root_span_id: "1111111111111111",
          recording_policy: "full_structured",
          is_resumed: false,
          created_at: "2026-12-25T10:00:00Z",
        },
      ],
    };

    const { container } = render(<TraceExplorerPanel trace={trace} isLoading={false} />);

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).not.toBeNull();

    const unrelatedSpanLine = JSON.stringify({
      trace_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      span_id: "2222222222222222",
      name: "unrelated.span",
      start_time_ns: 1735120800000000000,
      end_time_ns: 1735120800050000000,
      status: "OK",
      attributes: {},
      links: [],
    });

    const file = new File([unrelatedSpanLine], "other-run.jsonl", { type: "application/jsonl" });
    await user.upload(fileInput, file);

    // Must be isolated and NOT shown in the run's waterfall by default
    expect(
      await screen.findByText(/Imported trace excluded from this run's waterfall/i),
    ).toBeInTheDocument();
    expect(screen.queryByText("unrelated.span")).not.toBeInTheDocument();

    // Explicit opt-in reveals it as an unassociated trace
    await user.click(screen.getByRole("button", { name: "Inspect as unassociated trace" }));
    expect(await screen.findByText("unrelated.span")).toBeInTheDocument();
  });

  it("restores focus to the triggering button when ConfirmDialog closes via Escape", async () => {
    const user = userEvent.setup();
    const onCancel = vi.fn();

    function Wrapper({ open }: { open: boolean }) {
      return (
        <div>
          <button type="button">Trigger action</button>
          <ConfirmDialog
            open={open}
            title="Confirm test"
            description="Testing focus restoration."
            confirmLabel="Proceed"
            onConfirm={vi.fn()}
            onCancel={onCancel}
          />
        </div>
      );
    }

    const { rerender } = render(<Wrapper open={false} />);
    const trigger = screen.getByRole("button", { name: "Trigger action" });
    trigger.focus();
    expect(trigger).toHaveFocus();

    rerender(<Wrapper open={true} />);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalledTimes(1);

    rerender(<Wrapper open={false} />);
    expect(trigger).toHaveFocus();
  });
});
