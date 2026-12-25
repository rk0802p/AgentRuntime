import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { StudioApiError } from "./errors";
import {
  parseApprovalList,
  parseApprovalSummary,
  parseAttemptList,
  parseAuthMe,
  parseCancelRunResponse,
  parseEventPage,
  parseHealthResponse,
  parseMetricsSummary,
  parseReplayResponse,
  parseRunAccepted,
  parseRunDetail,
  parseRunList,
  parseRunMetrics,
  parseRunTrace,
  parseRuntimeStatus,
  parseStepList,
  parseToolInventory,
  parseWorkflowDetail,
  parseWorkflowList,
} from "./validators";
import type {
  ApprovalDecisionRequest,
  ApprovalSummaryResponse,
  AttemptSummaryResponse,
  AuthMeResponse,
  CancelRunRequest,
  CancelRunResponse,
  DatabaseIntegrityResponse,
  EventPageResponse,
  HealthResponse,
  PersistedMetricsSummary,
  ReplayRequest,
  ReplayResponse,
  RunAcceptedResponse,
  RunDetailResponse,
  RunListItem,
  RunMetricsResponse,
  RunSubmitRequest,
  RunTraceResponse,
  SafeRuntimeStatus,
  StepSummaryResponse,
  ToolInventoryResponse,
  WorkflowDetailResponse,
  WorkflowSummary,
} from "@/types/api";

export function parseTotalCountHeader(headers: Headers): number | null {
  const raw = headers.get("x-total-count");
  if (!raw) {
    return null;
  }
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) {
    return null;
  }
  const parsed = Number(trimmed);
  return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
}

export interface PagedList<T> {
  items: T[];
  totalCount: number | null;
}

export interface ApiClientOptions {
  baseUrl?: string;
  timeoutMs?: number;
  getToken?: () => string | null;
  fetchImpl?: typeof fetch;
}

export interface RequestOptions {
  signal?: AbortSignal;
  timeoutMs?: number;
  tokenOverride?: string | null;
  skipAuth?: boolean;
  method?: "GET" | "POST";
  body?: unknown;
}

export interface ListApprovalsParams {
  runId?: string | null;
  status?: string | null;
  limit?: number;
  offset?: number;
}

export interface ListWorkflowsParams {
  limit?: number;
  offset?: number;
  search?: string | null;
}

export interface ListRunsParams {
  limit?: number;
  offset?: number;
  status?: string | null;
  workflowName?: string | null;
}

export interface ListEventsParams {
  fromSequence?: number | null;
  toSequence?: number | null;
  stepId?: string | null;
  eventType?: string | null;
  offset?: number;
  limit?: number;
}

export function buildAuthHeader(token: string | null | undefined): Record<string, string> {
  const trimmed = token?.trim();
  if (!trimmed) {
    return {};
  }
  return { Authorization: `Bearer ${trimmed}` };
}

function buildQueryString(params: Record<string, string | number | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") {
      sp.set(key, String(value));
    }
  }
  const encoded = sp.toString();
  return encoded ? `?${encoded}` : "";
}

function isErrorEnvelope(
  data: unknown,
): data is { error: { code: string; message: string; request_id?: string } } {
  if (typeof data !== "object" || data === null || !("error" in data)) {
    return false;
  }
  const err = data.error;
  if (typeof err !== "object" || err === null) {
    return false;
  }
  const code = (err as { code?: unknown }).code;
  const message = (err as { message?: unknown }).message;
  return typeof code === "string" && typeof message === "string";
}

export async function parseErrorResponse(response: Response): Promise<StudioApiError> {
  const status = response.status;
  const headerReqId = response.headers.get("x-request-id");
  const kind =
    status === 401
      ? "unauthorized"
      : status === 403
        ? "forbidden"
        : status === 409
          ? "conflict"
          : "http";

  let text: string;
  try {
    text = await response.text();
  } catch {
    return new StudioApiError({
      kind,
      status,
      code: `HTTP_${status}`,
      message: response.statusText || `Request failed with status ${status}.`,
      requestId: headerReqId,
    });
  }

  if (text.trim().length > 0) {
    try {
      const parsed: unknown = JSON.parse(text);
      if (isErrorEnvelope(parsed)) {
        return new StudioApiError({
          kind,
          status,
          code: parsed.error.code,
          message: parsed.error.message,
          requestId: parsed.error.request_id ?? headerReqId,
        });
      }
    } catch {
      // Non-JSON error body; fall through to safe generic message.
    }
  }

  return new StudioApiError({
    kind,
    status,
    code: status === 401 ? "UNAUTHORIZED" : status === 403 ? "FORBIDDEN" : `HTTP_${status}`,
    message: response.statusText || `Request failed with HTTP ${status}.`,
    requestId: headerReqId,
  });
}

export function createApiClient(options: ApiClientOptions = {}) {
  const baseUrl = (options.baseUrl ?? STUDIO_CONFIG.apiBaseUrl).replace(/\/+$/, "");
  const defaultTimeoutMs = options.timeoutMs ?? STUDIO_CONFIG.defaultRequestTimeoutMs;
  const getToken = options.getToken ?? (() => null);
  const fetchImpl =
    options.fetchImpl ?? ((input: RequestInfo | URL, init?: RequestInit) => fetch(input, init));

  async function requestJsonWithHeaders(
    path: string,
    reqOpts: RequestOptions = {},
  ): Promise<{ data: unknown; headers: Headers }> {
    const url = `${baseUrl}${path}`;
    const timeoutMs = reqOpts.timeoutMs ?? defaultTimeoutMs;
    const controller = new AbortController();
    const timeoutState = { expired: false };

    const timer = setTimeout(() => {
      timeoutState.expired = true;
      controller.abort();
    }, timeoutMs);

    const onExternalAbort = () => {
      controller.abort();
    };
    if (reqOpts.signal) {
      if (reqOpts.signal.aborted) {
        clearTimeout(timer);
        throw new StudioApiError({
          kind: "aborted",
          code: "REQUEST_ABORTED",
          message: "Request was cancelled.",
        });
      }
      reqOpts.signal.addEventListener("abort", onExternalAbort, { once: true });
    }

    const token = reqOpts.skipAuth
      ? null
      : reqOpts.tokenOverride !== undefined
        ? reqOpts.tokenOverride
        : getToken();

    const method = reqOpts.method ?? "GET";
    const headers: Record<string, string> = {
      Accept: "application/json",
      ...buildAuthHeader(token),
    };
    let serializedBody: string | undefined;
    if (reqOpts.body !== undefined) {
      headers["Content-Type"] = "application/json";
      serializedBody = JSON.stringify(reqOpts.body);
    }

    try {
      const response = await fetchImpl(url, {
        method,
        headers,
        body: serializedBody,
        signal: controller.signal,
        credentials: "omit",
        cache: "no-store",
      });

      if (!response.ok) {
        throw await parseErrorResponse(response);
      }

      const contentType = response.headers.get("content-type") ?? "";
      const rawText = await response.text();
      if (!contentType.includes("application/json") && rawText.trim().startsWith("<")) {
        throw new StudioApiError({
          kind: "malformed_response",
          code: "NON_JSON_RESPONSE",
          status: response.status,
          message:
            "Runtime API returned HTML instead of JSON. Check that the local API proxy is configured and the server is running.",
        });
      }

      try {
        return { data: JSON.parse(rawText) as unknown, headers: response.headers };
      } catch {
        throw new StudioApiError({
          kind: "malformed_response",
          code: "INVALID_JSON",
          status: response.status,
          message: "Runtime API returned invalid JSON.",
        });
      }
    } catch (error) {
      if (error instanceof StudioApiError) {
        throw error;
      }
      if (timeoutState.expired) {
        throw new StudioApiError({
          kind: "timeout",
          code: "REQUEST_TIMEOUT",
          message: `Request timed out after ${timeoutMs} ms.`,
        });
      }
      if (error instanceof DOMException && error.name === "AbortError") {
        throw new StudioApiError({
          kind: "aborted",
          code: "REQUEST_ABORTED",
          message: "Request was cancelled.",
        });
      }
      throw new StudioApiError({
        kind: "network",
        code: "RUNTIME_UNREACHABLE",
        message:
          "Unable to reach the local AgentRuntime API. Confirm the server is running on 127.0.0.1.",
      });
    } finally {
      clearTimeout(timer);
      reqOpts.signal?.removeEventListener("abort", onExternalAbort);
    }
  }

  async function requestJson(path: string, reqOpts: RequestOptions = {}): Promise<unknown> {
    const result = await requestJsonWithHeaders(path, reqOpts);
    return result.data;
  }

  return {
    async getHealth(reqOpts: RequestOptions = {}): Promise<HealthResponse> {
      const data = await requestJson("/health", { ...reqOpts, skipAuth: true });
      return parseHealthResponse(data);
    },

    async getRuntimeStatus(reqOpts: RequestOptions = {}): Promise<SafeRuntimeStatus> {
      const data = await requestJson("/api/v1/runtime/status", reqOpts);
      return parseRuntimeStatus(data);
    },

    async getDatabaseIntegrity(reqOpts: RequestOptions = {}): Promise<DatabaseIntegrityResponse> {
      const data = await requestJson("/api/v1/runtime/db-check", reqOpts);
      if (
        typeof data !== "object" ||
        data === null ||
        typeof (data as { ok?: unknown }).ok !== "boolean" ||
        !Array.isArray((data as { integrity_messages?: unknown }).integrity_messages) ||
        !Array.isArray((data as { foreign_key_violations?: unknown }).foreign_key_violations)
      ) {
        throw new StudioApiError({
          kind: "malformed_response",
          code: "INVALID_DB_CHECK_RESPONSE",
          message: "Database integrity check returned an unexpected payload.",
        });
      }
      return data as DatabaseIntegrityResponse;
    },

    async getMetrics(reqOpts: RequestOptions = {}): Promise<PersistedMetricsSummary> {
      const data = await requestJson("/api/v1/metrics", reqOpts);
      return parseMetricsSummary(data);
    },

    async listWorkflows(
      params: ListWorkflowsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<WorkflowSummary[]> {
      const page = await this.listWorkflowsPage(params, reqOpts);
      return page.items;
    },

    async listWorkflowsPage(
      params: ListWorkflowsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<PagedList<WorkflowSummary>> {
      const qs = buildQueryString({
        limit: params.limit ?? STUDIO_CONFIG.defaultPageSize,
        offset: params.offset ?? 0,
        search: params.search?.trim() || undefined,
      });
      const { data, headers } = await requestJsonWithHeaders(`/api/v1/workflows${qs}`, reqOpts);
      return {
        items: parseWorkflowList(data),
        totalCount: parseTotalCountHeader(headers),
      };
    },

    async listRuns(
      params: ListRunsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<RunListItem[]> {
      const page = await this.listRunsPage(params, reqOpts);
      return page.items;
    },

    async listRunsPage(
      params: ListRunsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<PagedList<RunListItem>> {
      const qs = buildQueryString({
        limit: params.limit ?? STUDIO_CONFIG.defaultPageSize,
        offset: params.offset ?? 0,
        status: params.status ?? null,
        workflow_name: params.workflowName ?? null,
      });
      const { data, headers } = await requestJsonWithHeaders(`/api/v1/runs${qs}`, reqOpts);
      return {
        items: parseRunList(data),
        totalCount: parseTotalCountHeader(headers),
      };
    },

    async getWorkflow(
      workflowVersionId: string,
      reqOpts: RequestOptions = {},
    ): Promise<WorkflowDetailResponse> {
      const data = await requestJson(
        `/api/v1/workflows/${encodeURIComponent(workflowVersionId)}`,
        reqOpts,
      );
      return parseWorkflowDetail(data);
    },

    async getRun(runId: string, reqOpts: RequestOptions = {}): Promise<RunDetailResponse> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}`, reqOpts);
      return parseRunDetail(data);
    },

    async getRunSteps(runId: string, reqOpts: RequestOptions = {}): Promise<StepSummaryResponse[]> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/steps`, reqOpts);
      return parseStepList(data);
    },

    async getRunAttempts(
      runId: string,
      reqOpts: RequestOptions = {},
    ): Promise<AttemptSummaryResponse[]> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/attempts`, reqOpts);
      return parseAttemptList(data);
    },

    async listRunEvents(
      runId: string,
      params: ListEventsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<EventPageResponse> {
      const qs = buildQueryString({
        from_sequence: params.fromSequence ?? null,
        to_sequence: params.toSequence ?? null,
        step_id: params.stepId ?? null,
        event_type: params.eventType ?? null,
        offset: params.offset ?? 0,
        limit: params.limit ?? 100,
      });
      const data = await requestJson(
        `/api/v1/runs/${encodeURIComponent(runId)}/events${qs}`,
        reqOpts,
      );
      return parseEventPage(data);
    },

    async getRunTrace(runId: string, reqOpts: RequestOptions = {}): Promise<RunTraceResponse> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/trace`, reqOpts);
      return parseRunTrace(data);
    },

    async getRunMetrics(runId: string, reqOpts: RequestOptions = {}): Promise<RunMetricsResponse> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/metrics`, reqOpts);
      return parseRunMetrics(data);
    },

    // -----------------------------------------------------------------------
    // Stage 14C — Identity, approvals, operational controls, replay & tools
    // -----------------------------------------------------------------------

    async getAuthMe(reqOpts: RequestOptions = {}): Promise<AuthMeResponse> {
      const data = await requestJson("/api/v1/auth/me", reqOpts);
      return parseAuthMe(data);
    },

    async listApprovals(
      params: ListApprovalsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<ApprovalSummaryResponse[]> {
      const qs = buildQueryString({
        run_id: params.runId ?? null,
        status: params.status ?? "requested",
        limit: params.limit ?? 100,
        offset: params.offset ?? 0,
      });
      const data = await requestJson(`/api/v1/approvals${qs}`, reqOpts);
      return parseApprovalList(data);
    },

    async getApproval(
      approvalId: string,
      reqOpts: RequestOptions = {},
    ): Promise<ApprovalSummaryResponse> {
      const data = await requestJson(
        `/api/v1/approvals/${encodeURIComponent(approvalId)}`,
        reqOpts,
      );
      return parseApprovalSummary(data);
    },

    async decideApproval(
      approvalId: string,
      body: ApprovalDecisionRequest,
      reqOpts: RequestOptions = {},
    ): Promise<ApprovalSummaryResponse> {
      const data = await requestJson(
        `/api/v1/approvals/${encodeURIComponent(approvalId)}/decision`,
        { ...reqOpts, method: "POST", body },
      );
      return parseApprovalSummary(data);
    },

    async submitRun(
      body: RunSubmitRequest,
      reqOpts: RequestOptions = {},
    ): Promise<RunAcceptedResponse> {
      const data = await requestJson("/api/v1/runs", { ...reqOpts, method: "POST", body });
      return parseRunAccepted(data);
    },

    async resumeRun(runId: string, reqOpts: RequestOptions = {}): Promise<RunAcceptedResponse> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/resume`, {
        ...reqOpts,
        method: "POST",
        timeoutMs: reqOpts.timeoutMs ?? 60_000,
      });
      return parseRunAccepted(data);
    },

    async cancelRun(
      runId: string,
      body: CancelRunRequest = {},
      reqOpts: RequestOptions = {},
    ): Promise<CancelRunResponse> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/cancel`, {
        ...reqOpts,
        method: "POST",
        body,
      });
      return parseCancelRunResponse(data);
    },

    async replayRun(
      runId: string,
      body: ReplayRequest = { mode: "full_structured" },
      reqOpts: RequestOptions = {},
    ): Promise<ReplayResponse> {
      const data = await requestJson(`/api/v1/runs/${encodeURIComponent(runId)}/replay`, {
        ...reqOpts,
        method: "POST",
        body,
      });
      return parseReplayResponse(data);
    },

    async listTools(reqOpts: RequestOptions = {}): Promise<ToolInventoryResponse[]> {
      const data = await requestJson("/api/v1/tools", reqOpts);
      return parseToolInventory(data);
    },
  };
}

export type StudioApiClient = ReturnType<typeof createApiClient>;
