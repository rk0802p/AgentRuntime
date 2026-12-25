export interface RunListKeyParams {
  limit: number;
  offset: number;
  status: string | null;
  workflowName: string | null;
}

export interface WorkflowListKeyParams {
  limit: number;
  offset: number;
  search?: string | null;
}

export interface EventListKeyParams {
  fromSequence?: number | null;
  toSequence?: number | null;
  stepId?: string | null;
  eventType?: string | null;
  offset: number;
  limit: number;
}

export interface ApprovalListKeyParams {
  runId?: string | null;
  status?: string | null;
  limit: number;
  offset: number;
}

/**
 * Centralized TanStack Query keys.
 *
 * Including sessionId in authenticated keys prevents a response from an older
 * session from populating the cache of a newly connected session.
 */
export const queryKeys = {
  health: () => ["runtime", "health"] as const,
  authenticatedRoot: (sessionId: number) => ["session", sessionId] as const,
  authMe: (sessionId: number) => ["session", sessionId, "auth", "me"] as const,
  runtimeStatus: (sessionId: number) => ["session", sessionId, "runtime", "status"] as const,
  metrics: (sessionId: number) => ["session", sessionId, "metrics"] as const,
  workflows: (sessionId: number, params: WorkflowListKeyParams) =>
    ["session", sessionId, "workflows", params] as const,
  workflowDetail: (sessionId: number, workflowVersionId: string) =>
    ["session", sessionId, "workflow", workflowVersionId] as const,
  runs: (sessionId: number, params: RunListKeyParams) =>
    ["session", sessionId, "runs", params] as const,
  runDetail: (sessionId: number, runId: string) =>
    ["session", sessionId, "run", runId, "detail"] as const,
  runAttempts: (sessionId: number, runId: string) =>
    ["session", sessionId, "run", runId, "attempts"] as const,
  runEvents: (sessionId: number, runId: string, params: EventListKeyParams) =>
    ["session", sessionId, "run", runId, "events", params] as const,
  runTrace: (sessionId: number, runId: string) =>
    ["session", sessionId, "run", runId, "trace"] as const,
  runMetrics: (sessionId: number, runId: string) =>
    ["session", sessionId, "run", runId, "metrics"] as const,
  approvals: (sessionId: number, params: ApprovalListKeyParams) =>
    ["session", sessionId, "approvals", params] as const,
  approvalDetail: (sessionId: number, approvalId: string) =>
    ["session", sessionId, "approval", approvalId] as const,
  tools: (sessionId: number) => ["session", sessionId, "tools"] as const,
} as const;
