import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/features/auth/AuthContext";
import { isAuthFailure, StudioApiError } from "@/lib/api/errors";
import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { queryKeys, type EventListKeyParams } from "@/lib/query/keys";
import { getRunStatusMeta } from "@/lib/formatting/format";

/**
 * Shared health query (unauthenticated).
 * Only polls gently every 15 seconds while mounted.
 */
export function useRuntimeHealthQuery() {
  const { apiClient } = useAuth();
  return useQuery({
    queryKey: queryKeys.health(),
    queryFn: ({ signal }) => apiClient.getHealth({ signal }),
    refetchInterval: STUDIO_CONFIG.polling.healthMs,
    staleTime: 10_000,
    retry: false,
  });
}

function useDisconnectOnUnauthorized(error: unknown) {
  const { isAuthenticated, disconnect } = useAuth();
  useEffect(() => {
    if (isAuthenticated && error instanceof StudioApiError && error.kind === "unauthorized") {
      disconnect(error);
    }
  }, [disconnect, error, isAuthenticated]);
}

export function useRuntimeStatusQuery(enabled = true) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const query = useQuery({
    queryKey: queryKeys.runtimeStatus(sessionId),
    queryFn: ({ signal }) => apiClient.getRuntimeStatus({ signal }),
    enabled: isAuthenticated && enabled,
    staleTime: 10_000,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useMetricsQuery() {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const query = useQuery({
    queryKey: queryKeys.metrics(sessionId),
    queryFn: ({ signal }) => apiClient.getMetrics({ signal }),
    enabled: isAuthenticated,
    staleTime: 5_000,
    refetchInterval: (q) =>
      isAuthenticated && q.state.status !== "error"
        ? STUDIO_CONFIG.polling.overviewMetricsMs
        : false,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useWorkflowsQuery(params: { limit: number; offset: number }) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const query = useQuery({
    queryKey: queryKeys.workflows(sessionId, params),
    queryFn: ({ signal }) => apiClient.listWorkflows(params, { signal }),
    enabled: isAuthenticated,
    staleTime: STUDIO_CONFIG.polling.workflowsStaleMs,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useRunsQuery(params: {
  limit: number;
  offset: number;
  status: string | null;
  workflowName: string | null;
  pollIfActive?: boolean;
}) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const keyParams = {
    limit: params.limit,
    offset: params.offset,
    status: params.status,
    workflowName: params.workflowName,
  };
  const query = useQuery({
    queryKey: queryKeys.runs(sessionId, keyParams),
    queryFn: ({ signal }) => apiClient.listRuns(keyParams, { signal }),
    enabled: isAuthenticated,
    staleTime: STUDIO_CONFIG.polling.runsStaleMs,
    refetchInterval: (q) => {
      if (!isAuthenticated || params.pollIfActive === false) {
        return false;
      }
      if (q.state.status === "error") {
        return false;
      }
      const data = q.state.data;
      if (data && data.some((run) => getRunStatusMeta(run.status).isActive)) {
        return STUDIO_CONFIG.polling.activeRunsMs;
      }
      return false;
    },
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

// ---------------------------------------------------------------------------
// Stage 14B — Detail & observability queries (strictly session-scoped, read-only)
// ---------------------------------------------------------------------------

export function useWorkflowDetailQuery(workflowVersionId: string | null | undefined) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = workflowVersionId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.workflowDetail(sessionId, id),
    queryFn: ({ signal }) => apiClient.getWorkflow(id, { signal }),
    enabled: isAuthenticated && id.length > 0,
    // Immutable workflow definitions never change once persisted.
    staleTime: Infinity,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useRunDetailQuery(runId: string | null | undefined, pollIfActive = true) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = runId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.runDetail(sessionId, id),
    queryFn: ({ signal }) => apiClient.getRun(id, { signal }),
    enabled: isAuthenticated && id.length > 0,
    staleTime: STUDIO_CONFIG.polling.runsStaleMs,
    refetchInterval: (q) => {
      if (!isAuthenticated || !pollIfActive || q.state.status === "error") {
        return false;
      }
      const status = q.state.data?.status;
      if (status && getRunStatusMeta(status).isActive) {
        return STUDIO_CONFIG.polling.activeRunsMs;
      }
      return false;
    },
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useRunAttemptsQuery(runId: string | null | undefined, isActive = false) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = runId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.runAttempts(sessionId, id),
    queryFn: ({ signal }) => apiClient.getRunAttempts(id, { signal }),
    enabled: isAuthenticated && id.length > 0,
    staleTime: isActive ? STUDIO_CONFIG.polling.runsStaleMs : 30_000,
    refetchInterval: (q) =>
      isAuthenticated && isActive && q.state.status !== "error"
        ? STUDIO_CONFIG.polling.activeRunsMs
        : false,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useRunEventsQuery(
  runId: string | null | undefined,
  params: EventListKeyParams,
  isActive = false,
) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = runId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.runEvents(sessionId, id, params),
    queryFn: ({ signal }) => apiClient.listRunEvents(id, params, { signal }),
    enabled: isAuthenticated && id.length > 0,
    staleTime: isActive ? STUDIO_CONFIG.polling.runsStaleMs : 30_000,
    refetchInterval: (q) =>
      isAuthenticated && isActive && q.state.status !== "error"
        ? STUDIO_CONFIG.polling.activeRunsMs
        : false,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useRunTraceQuery(runId: string | null | undefined) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = runId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.runTrace(sessionId, id),
    queryFn: ({ signal }) => apiClient.getRunTrace(id, { signal }),
    enabled: isAuthenticated && id.length > 0,
    staleTime: 15_000,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useRunMetricsQuery(runId: string | null | undefined) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = runId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.runMetrics(sessionId, id),
    queryFn: ({ signal }) => apiClient.getRunMetrics(id, { signal }),
    enabled: isAuthenticated && id.length > 0,
    staleTime: 15_000,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}
