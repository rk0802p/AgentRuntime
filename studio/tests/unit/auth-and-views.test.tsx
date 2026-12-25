import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider, useAuth } from "@/features/auth/AuthContext";
import { createStudioQueryClient } from "@/lib/query/client";
import { StudioApiError } from "@/lib/api/errors";
import type { StudioApiClient } from "@/lib/api/client";
import { Pagination } from "@/components/ui/States";
import { ConnectPanel } from "@/features/auth/ConnectPanel";
import type { SafeRuntimeStatus } from "@/types/api";

const SAMPLE_STATUS: SafeRuntimeStatus = {
  version: "0.1.0",
  database_exists: true,
  database_path_present: true,
  read_only: false,
  is_open: true,
  owns_database: true,
  active_execution: false,
  max_concurrency: 4,
  policy_id: "default-deny",
  policy_version: "1.0.0",
  telemetry_enabled: false,
  dependencies: { cli: true, api: true, mcp: true, otel: true },
};

function makeFakeClient(overrides: Partial<StudioApiClient> = {}): StudioApiClient {
  return {
    getHealth: vi.fn().mockResolvedValue({ status: "ok", version: "0.1.0" }),
    getRuntimeStatus: vi.fn().mockResolvedValue(SAMPLE_STATUS),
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
      actor_id: "test-reader",
      role: "reader",
      capabilities: ["inspect", "replay", "view_approvals", "view_tools"],
    }),
    listApprovals: vi.fn().mockResolvedValue([]),
    getApproval: vi.fn(),
    decideApproval: vi.fn(),
    submitRun: vi.fn(),
    resumeRun: vi.fn(),
    cancelRun: vi.fn(),
    replayRun: vi.fn(),
    listTools: vi.fn().mockResolvedValue([]),
    ...overrides,
  };
}

function SessionProbe() {
  const { sessionId, isAuthenticated, disconnect, connect } = useAuth();
  return (
    <div>
      <span data-testid="session-id">{sessionId}</span>
      <span data-testid="auth-state">{isAuthenticated ? "connected" : "disconnected"}</span>
      <button type="button" onClick={() => void connect("second-valid-token-123456")}>
        Reconnect
      </button>
      <button type="button" onClick={() => disconnect()}>
        Disconnect
      </button>
    </div>
  );
}

describe("AuthProvider & session isolation", () => {
  it("shows error when backend rejects credentials with 401", async () => {
    const user = userEvent.setup();
    const client = makeFakeClient({
      getRuntimeStatus: vi.fn().mockRejectedValue(
        new StudioApiError({
          kind: "unauthorized",
          status: 401,
          code: "INVALID_CREDENTIALS",
          message: "Invalid authentication credentials.",
          requestId: "req_401",
        }),
      ),
    });
    const qc = createStudioQueryClient();

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider apiClientOverride={client}>
            <ConnectPanel />
            <SessionProbe />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.type(screen.getByLabelText("Bearer token"), "bad-token-1234567890");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(await screen.findByText("Invalid authentication credentials.")).toBeInTheDocument();
    expect(screen.getByTestId("auth-state")).toHaveTextContent("disconnected");
  });

  it("clears authenticated query cache and increments sessionId on disconnect and reconnect", async () => {
    const user = userEvent.setup();
    const client = makeFakeClient();
    const qc = createStudioQueryClient();

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider apiClientOverride={client}>
            <ConnectPanel />
            <SessionProbe />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.type(screen.getByLabelText("Bearer token"), "valid-reader-token-123456");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    await waitFor(() => {
      expect(screen.getByTestId("auth-state")).toHaveTextContent("connected");
    });

    const firstSessionId = Number(screen.getByTestId("session-id").textContent);
    expect(qc.getQueryData(["session", firstSessionId, "runtime", "status"])).toEqual(
      SAMPLE_STATUS,
    );

    await user.click(screen.getByRole("button", { name: "Disconnect" }));

    await waitFor(() => {
      expect(screen.getByTestId("auth-state")).toHaveTextContent("disconnected");
      expect(qc.getQueryData(["session", firstSessionId, "runtime", "status"])).toBeUndefined();
    });

    const afterDisconnectId = Number(screen.getByTestId("session-id").textContent);
    expect(afterDisconnectId).toBeGreaterThan(firstSessionId);

    await user.click(screen.getByRole("button", { name: "Reconnect" }));
    await waitFor(() => {
      expect(screen.getByTestId("auth-state")).toHaveTextContent("connected");
    });
    expect(Number(screen.getByTestId("session-id").textContent)).toBeGreaterThan(afterDisconnectId);
  });

  it("never stores bearer tokens in localStorage or sessionStorage", async () => {
    localStorage.clear();
    sessionStorage.clear();
    const user = userEvent.setup();
    const getStatusSpy = vi.fn().mockResolvedValue(SAMPLE_STATUS);
    const client = makeFakeClient({ getRuntimeStatus: getStatusSpy });
    const qc = createStudioQueryClient();

    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider apiClientOverride={client}>
            <ConnectPanel />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.type(screen.getByLabelText("Bearer token"), "super-secret-reader-token-9999");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    await waitFor(() => {
      expect(getStatusSpy).toHaveBeenCalledTimes(1);
    });
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});

describe("Pagination", () => {
  it("disables Previous at offset 0 and Next when page is not full", () => {
    const onChange = vi.fn();
    render(<Pagination offset={0} limit={20} itemCount={5} onChangeOffset={onChange} />);
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(screen.getByText(/API omits global total count/i)).toBeInTheDocument();
  });

  it("enables Next when returned page is full", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Pagination offset={20} limit={20} itemCount={20} onChangeOffset={onChange} />);
    await user.click(screen.getByRole("button", { name: "Previous" }));
    expect(onChange).toHaveBeenCalledWith(0);
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(onChange).toHaveBeenCalledWith(40);
  });
});
