export interface RunListKeyParams {
  limit: number;
  offset: number;
  status: string | null;
  workflowName: string | null;
}

export interface WorkflowListKeyParams {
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
  runtimeStatus: (sessionId: number) => ["session", sessionId, "runtime", "status"] as const,
  metrics: (sessionId: number) => ["session", sessionId, "metrics"] as const,
  workflows: (sessionId: number, params: WorkflowListKeyParams) =>
    ["session", sessionId, "workflows", params] as const,
  runs: (sessionId: number, params: RunListKeyParams) =>
    ["session", sessionId, "runs", params] as const,
} as const;
