import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/features/auth/AuthContext";
import { isAuthFailure, StudioApiError } from "@/lib/api/errors";
import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { queryKeys } from "@/lib/query/keys";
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
