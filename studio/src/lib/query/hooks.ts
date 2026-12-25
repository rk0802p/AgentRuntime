import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/features/auth/AuthContext";
import { isAuthFailure, StudioApiError } from "@/lib/api/errors";
import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { queryKeys, type ApprovalListKeyParams, type EventListKeyParams } from "@/lib/query/keys";
import { getRunStatusMeta } from "@/lib/formatting/format";
import type {
  ApprovalDecisionRequest,
  CancelRunRequest,
  ReplayRequest,
  RunSubmitRequest,
} from "@/types/api";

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

function useSessionRef(sessionId: number) {
  const ref = useRef(sessionId);
  useEffect(() => {
    ref.current = sessionId;
  }, [sessionId]);
  return ref;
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

export function useWorkflowsQuery(params: {
  limit: number;
  offset: number;
  search?: string | null;
}) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const query = useQuery({
    queryKey: queryKeys.workflows(sessionId, params),
    queryFn: ({ signal }) => apiClient.listWorkflowsPage(params, { signal }),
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
    queryFn: ({ signal }) => apiClient.listRunsPage(keyParams, { signal }),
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
      if (data && data.items.some((run) => getRunStatusMeta(run.status).isActive)) {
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

// ---------------------------------------------------------------------------
// Stage 14C — Approvals, tools & session-scoped operational mutations
// ---------------------------------------------------------------------------

export function useApprovalsQuery(params: ApprovalListKeyParams, poll = true) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const query = useQuery({
    queryKey: queryKeys.approvals(sessionId, params),
    queryFn: ({ signal }) => apiClient.listApprovals(params, { signal }),
    enabled: isAuthenticated,
    staleTime: 5_000,
    refetchInterval: (q) => {
      if (!isAuthenticated || !poll || q.state.status === "error") {
        return false;
      }
      if (params.status === "requested" || params.status === "all" || !params.status) {
        return 10_000;
      }
      return false;
    },
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useApprovalDetailQuery(approvalId: string | null | undefined) {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const id = approvalId?.trim() ?? "";
  const query = useQuery({
    queryKey: queryKeys.approvalDetail(sessionId, id),
    queryFn: ({ signal }) => apiClient.getApproval(id, { signal }),
    enabled: isAuthenticated && id.length > 0,
    staleTime: 5_000,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

export function useToolsQuery() {
  const { apiClient, sessionId, isAuthenticated } = useAuth();
  const query = useQuery({
    queryKey: queryKeys.tools(sessionId),
    queryFn: ({ signal }) => apiClient.listTools({ signal }),
    enabled: isAuthenticated,
    staleTime: STUDIO_CONFIG.polling.workflowsStaleMs,
    retry: (count, err) => !isAuthFailure(err) && count < 1,
  });
  useDisconnectOnUnauthorized(query.error);
  return query;
}

/**
 * Submit a durable run (defaults to 202 Accepted submit-only).
 * Never auto-retries mutations; caller preserves idempotency_key across manual retries.
 */
export function useSubmitRunMutation() {
  const { apiClient, sessionId, disconnect } = useAuth();
  const queryClient = useQueryClient();
  const sessionRef = useSessionRef(sessionId);

  return useMutation({
    retry: false,
    mutationFn: async (body: RunSubmitRequest) => {
      const startedSession = sessionRef.current;
      const result = await apiClient.submitRun(body);
      return { result, startedSession };
    },
    onSuccess: ({ startedSession }) => {
      if (sessionRef.current !== startedSession) return;
      void queryClient.invalidateQueries({ queryKey: ["session", startedSession, "runs"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.metrics(startedSession) });
    },
    onError: (err) => {
      if (err instanceof StudioApiError && err.kind === "unauthorized") {
        disconnect(err);
      }
    },
  });
}

export function useResumeRunMutation() {
  const { apiClient, sessionId, disconnect } = useAuth();
  const queryClient = useQueryClient();
  const sessionRef = useSessionRef(sessionId);

  return useMutation({
    retry: false,
    mutationFn: async (runId: string) => {
      const startedSession = sessionRef.current;
      const result = await apiClient.resumeRun(runId);
      return { result, startedSession, runId };
    },
    onSettled: (data, _err, runId) => {
      const targetSession = data?.startedSession ?? sessionId;
      if (sessionRef.current !== targetSession) return;
      void queryClient.invalidateQueries({ queryKey: ["session", targetSession, "run", runId] });
      void queryClient.invalidateQueries({ queryKey: ["session", targetSession, "runs"] });
      void queryClient.invalidateQueries({ queryKey: ["session", targetSession, "approvals"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.metrics(targetSession) });
    },
    onError: (err) => {
      if (err instanceof StudioApiError && err.kind === "unauthorized") {
        disconnect(err);
      }
    },
  });
}

export function useCancelRunMutation() {
  const { apiClient, sessionId, disconnect } = useAuth();
  const queryClient = useQueryClient();
  const sessionRef = useSessionRef(sessionId);

  return useMutation({
    retry: false,
    mutationFn: async ({ runId, body }: { runId: string; body: CancelRunRequest }) => {
      const startedSession = sessionRef.current;
      const result = await apiClient.cancelRun(runId, body);
      return { result, startedSession, runId };
    },
    onSettled: (data, _err, vars) => {
      const targetSession = data?.startedSession ?? sessionId;
      if (sessionRef.current !== targetSession) return;
      void queryClient.invalidateQueries({
        queryKey: ["session", targetSession, "run", vars.runId],
      });
      void queryClient.invalidateQueries({ queryKey: ["session", targetSession, "runs"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.metrics(targetSession) });
    },
    onError: (err) => {
      if (err instanceof StudioApiError && err.kind === "unauthorized") {
        disconnect(err);
      }
    },
  });
}

export function useDecideApprovalMutation() {
  const { apiClient, sessionId, disconnect } = useAuth();
  const queryClient = useQueryClient();
  const sessionRef = useSessionRef(sessionId);

  return useMutation({
    retry: false,
    mutationFn: async ({
      approvalId,
      body,
      runId,
    }: {
      approvalId: string;
      body: ApprovalDecisionRequest;
      runId?: string;
    }) => {
      const startedSession = sessionRef.current;
      const result = await apiClient.decideApproval(approvalId, body);
      return { result, startedSession, runId: runId ?? result.run_id };
    },
    onSettled: (data, _err, vars) => {
      const targetSession = data?.startedSession ?? sessionId;
      if (sessionRef.current !== targetSession) return;
      void queryClient.invalidateQueries({ queryKey: ["session", targetSession, "approvals"] });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.approvalDetail(targetSession, vars.approvalId),
      });
      const targetRunId = vars.runId ?? data?.runId;
      if (targetRunId) {
        void queryClient.invalidateQueries({
          queryKey: ["session", targetSession, "run", targetRunId],
        });
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.metrics(targetSession) });
    },
    onError: (err) => {
      if (err instanceof StudioApiError && err.kind === "unauthorized") {
        disconnect(err);
      }
    },
  });
}

/**
 * Side-effect-free historical replay verification.
 * Exposed as HTTP POST by the API, but strictly read-only in runtime semantics.
 */
export function useReplayRunMutation() {
  const { apiClient, sessionId, disconnect } = useAuth();
  const sessionRef = useSessionRef(sessionId);

  return useMutation({
    retry: false,
    mutationFn: async ({ runId, body }: { runId: string; body?: ReplayRequest }) => {
      const startedSession = sessionRef.current;
      const result = await apiClient.replayRun(runId, body);
      return { result, startedSession };
    },
    onError: (err) => {
      if (err instanceof StudioApiError && err.kind === "unauthorized") {
        disconnect(err);
      }
    },
  });
}
