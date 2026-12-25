import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import {
  getApprovalActionAvailability,
  getApprovalStatusMeta,
  getReplayStatusMeta,
  getRunActionAvailability,
} from "@/lib/operations/actionPolicy";
import { isAmbiguousMutationError, StudioApiError } from "@/lib/api/errors";
import {
  parseApprovalList,
  parseAuthMe,
  parseOtelSpansJsonl,
  parseReplayResponse,
  parseRunAccepted,
  parseToolInventory,
} from "@/lib/api/validators";
import { AuthProvider } from "@/features/auth/AuthContext";
import { createStudioQueryClient } from "@/lib/query/client";
import type { StudioApiClient } from "@/lib/api/client";
import { SubmitRunDialog } from "@/features/runs/components/SubmitRunDialog";
import { ReplayPanel } from "@/features/replay/ReplayPanel";
import type { WorkflowSummary } from "@/types/api";

const SAMPLE_WORKFLOW: WorkflowSummary = {
  workflow_version_id: "wfv_123",
  name: "sample_pipeline",
  version: "1.0.0",
  definition_hash: "abcdef0123456789",
  step_count: 2,
  created_at: "2026-12-25T10:00:00Z",
};

function makeClient(overrides: Partial<StudioApiClient> = {}): StudioApiClient {
  return {
    getHealth: vi.fn().mockResolvedValue({ status: "ok", version: "0.1.0" }),
    getRuntimeStatus: vi.fn().mockResolvedValue({
      version: "0.1.0",
      database_exists: true,
      database_path_present: true,
      read_only: false,
      is_open: true,
      owns_database: true,
      active_execution: false,
      max_concurrency: 4,
      policy_id: "p",
      policy_version: "1.0.0",
      telemetry_enabled: false,
      dependencies: { cli: true, api: true, mcp: true, otel: true },
    }),
    getDatabaseIntegrity: vi.fn().mockResolvedValue({
      ok: true,
      integrity_messages: ["ok"],
      foreign_key_violations: [],
    }),
    getMetrics: vi.fn(),
    listWorkflows: vi.fn().mockResolvedValue([]),
    listWorkflowsPage: vi.fn().mockResolvedValue({ items: [], totalCount: 0 }),
    listRuns: vi.fn().mockResolvedValue([]),
    listRunsPage: vi.fn().mockResolvedValue({ items: [], totalCount: 0 }),
    getWorkflow: vi.fn(),
    getRun: vi.fn(),
    getRunSteps: vi.fn().mockResolvedValue([]),
    getRunAttempts: vi.fn().mockResolvedValue([]),
    listRunEvents: vi.fn().mockResolvedValue({
      run_id: "",
      total_matching: 0,
      offset: 0,
      limit: 50,
      events: [],
    }),
    getRunTrace: vi.fn(),
    getRunMetrics: vi.fn(),
    getAuthMe: vi.fn().mockResolvedValue({
      actor_id: "op-1",
      role: "operator",
      capabilities: [
        "inspect",
        "replay",
        "submit_run",
        "resume_run",
        "cancel_run",
        "decide_approval",
      ],
    }),
    listApprovals: vi.fn().mockResolvedValue([]),
    getApproval: vi.fn(),
    decideApproval: vi.fn(),
    submitRun: vi.fn().mockResolvedValue({
      run_id: "run_abc",
      status: "pending",
      workflow_version_id: "wfv_123",
      deduplicated: false,
    }),
    resumeRun: vi.fn(),
    cancelRun: vi.fn(),
    replayRun: vi.fn().mockResolvedValue({
      run_id: "run_abc",
      workflow_name: "sample_pipeline",
      workflow_version: "1.0.0",
      mode: "full_structured",
      verification_status: "verified",
      events_processed: 8,
      recorded_model_calls: 1,
      recorded_tool_calls: 1,
      live_model_calls: 0,
      live_tool_calls: 0,
      mcp_connections: 0,
      state_matches: true,
      missing_records: [],
      inconsistencies: [],
    }),
    listTools: vi.fn().mockResolvedValue([]),
    ...overrides,
  };
}

describe("Stage 14C actionPolicy", () => {
  it("blocks resume on waiting_reconciliation and unknown future statuses", () => {
    const allowAll = () => true;
    const rec = getRunActionAvailability("waiting_reconciliation", allowAll);
    expect(rec.canResume).toBe(false);
    expect(rec.isReconciliationBlocked).toBe(true);

    const unknown = getRunActionAvailability("future_state_xyz", allowAll);
    expect(unknown.canResume).toBe(false);
    expect(unknown.canCancel).toBe(false);
    expect(unknown.isUnknownStatus).toBe(true);
  });

  it("enforces capability presentation for reader vs executor vs operator", () => {
    const reader = (cap: string) => cap === "inspect" || cap === "replay";
    expect(getRunActionAvailability("pending", reader).canResume).toBe(false);
    expect(getRunActionAvailability("running", reader).canCancel).toBe(false);
    expect(getApprovalActionAvailability("requested", reader).canDecide).toBe(false);

    const operator = () => true;
    expect(getApprovalActionAvailability("requested", operator).canDecide).toBe(true);
    expect(getApprovalActionAvailability("approved", operator).canDecide).toBe(false);
    expect(getApprovalActionAvailability("expired", operator).canDecide).toBe(false);
  });

  it("maps approval and replay statuses safely", () => {
    expect(getApprovalStatusMeta("requested").label).toBe("Pending Review");
    expect(getApprovalStatusMeta("weird").tone).toBe("reconcile");
    expect(getReplayStatusMeta("verified").tone).toBe("success");
    expect(getReplayStatusMeta("inconsistent").tone).toBe("danger");
  });
});

describe("Stage 14C error classification and validators", () => {
  it("classifies network, timeout, and malformed_response as ambiguous mutations", () => {
    expect(
      isAmbiguousMutationError(
        new StudioApiError({ kind: "network", code: "NET", message: "dropped" }),
      ),
    ).toBe(true);
    expect(
      isAmbiguousMutationError(
        new StudioApiError({ kind: "timeout", code: "TO", message: "timeout" }),
      ),
    ).toBe(true);
    expect(
      isAmbiguousMutationError(
        new StudioApiError({ kind: "conflict", status: 409, code: "CONFLICT", message: "stale" }),
      ),
    ).toBe(false);
    expect(
      isAmbiguousMutationError(
        new StudioApiError({ kind: "forbidden", status: 403, code: "FORBIDDEN", message: "nope" }),
      ),
    ).toBe(false);
  });

  it("validates Stage 14C API response payloads and rejects unsafe numeric ns timestamps", () => {
    expect(parseAuthMe({ actor_id: "u1", role: "reader", capabilities: ["inspect"] }).role).toBe(
      "reader",
    );
    expect(() => parseAuthMe({ actor_id: "u1", role: "superadmin", capabilities: [] })).toThrow(
      StudioApiError,
    );

    expect(
      parseRunAccepted({
        run_id: "r1",
        status: "pending",
        workflow_version_id: "wfv_1",
        deduplicated: false,
      }).deduplicated,
    ).toBe(false);

    expect(
      parseReplayResponse({
        run_id: "r1",
        workflow_name: "w",
        workflow_version: "1.0.0",
        mode: "full_structured",
        verification_status: "verified",
        events_processed: 4,
        recorded_model_calls: 0,
        recorded_tool_calls: 0,
        live_model_calls: 0,
        live_tool_calls: 0,
        mcp_connections: 0,
        state_matches: true,
        missing_records: [],
        inconsistencies: [],
      }).live_tool_calls,
    ).toBe(0);

    expect(
      parseApprovalList([
        {
          approval_id: "a1",
          run_id: "r1",
          step_run_id: "sr1",
          step_id: "s1",
          logical_operation_id: "lo1",
          tool_name: "t",
          tool_version: "1.0.0",
          argument_hash: "h",
          arguments_redacted: { summary: "ok" },
          policy_id: "p",
          policy_version: "1.0.0",
          status: "requested",
          reason: "needs review",
          expires_at: "2026-12-30T00:00:00Z",
        },
      ])[0]?.step_id,
    ).toBe("s1");

    expect(
      parseToolInventory([
        {
          name: "t",
          kind: "tool",
          version: "1.0.0",
          side_effect_category: "read_only",
          requires_approval: false,
          description: "desc",
        },
      ]),
    ).toHaveLength(1);

    // Unsafe JSONL exponent number (> MAX_SAFE_INTEGER) must not silently round.
    const { spans } = parseOtelSpansJsonl(
      '{"trace_id":"t1","span_id":"s1","name":"op","start_time_ns":1.735e+18,"end_time_ns":"1735000000000001000"}',
    );
    expect(spans[0]?.start_time_ns).toBe("");
    expect(spans[0]?.end_time_ns).toBe("1735000000000001000");
  });
});

describe("SubmitRunDialog idempotency & validation", () => {
  it("preserves the same idempotency key on ambiguous retry and regenerates when inputs change", async () => {
    const user = userEvent.setup();
    const seenKeys: string[] = [];
    const submitMock = vi.fn().mockImplementation((body: { idempotency_key?: string }) => {
      seenKeys.push(body.idempotency_key ?? "");
      if (seenKeys.length === 1) {
        return Promise.reject(
          new StudioApiError({
            kind: "network",
            code: "RUNTIME_UNREACHABLE",
            message: "Connection dropped",
          }),
        );
      }
      return Promise.resolve({
        run_id: "run_idem",
        status: "pending",
        workflow_version_id: "wfv_123",
        deduplicated: true,
      });
    });

    const qc = createStudioQueryClient();
    const client = makeClient({ submitRun: submitMock });

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider apiClientOverride={client}>
            <SubmitRunDialog open workflow={SAMPLE_WORKFLOW} onClose={vi.fn()} />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // First submit fails ambiguously
    await user.click(screen.getByRole("button", { name: "Submit Run (202)" }));
    expect(await screen.findByText(/Submission outcome unknown/i)).toBeInTheDocument();

    // Retry unchanged payload MUST reuse the exact same idempotency key
    await user.click(screen.getByRole("button", { name: "Submit Run (202)" }));
    expect(await screen.findByText(/Duplicate submission deduplicated/i)).toBeInTheDocument();
    expect(seenKeys[0]).toBeTruthy();
    expect(seenKeys[1]).toBe(seenKeys[0]);

    // Changing inputs MUST generate a new idempotency key
    const textarea = screen.getByLabelText(/Runtime Inputs/i);
    await user.clear(textarea);
    await user.type(textarea, '{{"x": 9}');
    await user.click(screen.getByRole("button", { name: "Submit Run (202)" }));
    await waitFor(() => expect(seenKeys).toHaveLength(3));
    expect(seenKeys[2]).not.toBe(seenKeys[0]);
  });

  it("rejects invalid JSON without calling the API", async () => {
    const user = userEvent.setup();
    const submitMock = vi.fn();
    const qc = createStudioQueryClient();
    const client = makeClient({ submitRun: submitMock });

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider apiClientOverride={client}>
            <SubmitRunDialog open workflow={SAMPLE_WORKFLOW} onClose={vi.fn()} />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const textarea = screen.getByLabelText(/Runtime Inputs/i);
    await user.clear(textarea);
    await user.type(textarea, "not-json");
    await user.click(screen.getByRole("button", { name: "Submit Run (202)" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/Invalid JSON/i);
    expect(submitMock).not.toHaveBeenCalled();
  });
});

describe("ReplayPanel", () => {
  it("displays verified replay with zero live side effects", async () => {
    const user = userEvent.setup();
    const qc = createStudioQueryClient();
    const client = makeClient();

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider apiClientOverride={client}>
            <ReplayPanel runId="run_abc" />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("button", { name: /Verify Replay/i }));
    expect(await screen.findByTestId("replay-live-model-calls")).toHaveTextContent("0");
    expect(screen.getByTestId("replay-live-tool-calls")).toHaveTextContent("0");
    expect(screen.getByTestId("replay-mcp-connections")).toHaveTextContent("0");
  });
});
