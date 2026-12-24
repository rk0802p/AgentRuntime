import { STUDIO_CONFIG } from "@/lib/configuration/config";
import { StudioApiError } from "./errors";
import {
  parseHealthResponse,
  parseMetricsSummary,
  parseRunList,
  parseRuntimeStatus,
  parseWorkflowList,
} from "./validators";
import type {
  HealthResponse,
  PersistedMetricsSummary,
  RunListItem,
  SafeRuntimeStatus,
  WorkflowSummary,
} from "@/types/api";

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
}

export interface ListWorkflowsParams {
  limit?: number;
  offset?: number;
}

export interface ListRunsParams {
  limit?: number;
  offset?: number;
  status?: string | null;
  workflowName?: string | null;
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
  const kind = status === 401 ? "unauthorized" : status === 403 ? "forbidden" : "http";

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

  async function requestJson(path: string, reqOpts: RequestOptions = {}): Promise<unknown> {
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

    const headers: Record<string, string> = {
      Accept: "application/json",
      ...buildAuthHeader(token),
    };

    try {
      const response = await fetchImpl(url, {
        method: "GET",
        headers,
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
        return JSON.parse(rawText) as unknown;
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

  return {
    async getHealth(reqOpts: RequestOptions = {}): Promise<HealthResponse> {
      const data = await requestJson("/health", { ...reqOpts, skipAuth: true });
      return parseHealthResponse(data);
    },

    async getRuntimeStatus(reqOpts: RequestOptions = {}): Promise<SafeRuntimeStatus> {
      const data = await requestJson("/api/v1/runtime/status", reqOpts);
      return parseRuntimeStatus(data);
    },

    async getMetrics(reqOpts: RequestOptions = {}): Promise<PersistedMetricsSummary> {
      const data = await requestJson("/api/v1/metrics", reqOpts);
      return parseMetricsSummary(data);
    },

    async listWorkflows(
      params: ListWorkflowsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<WorkflowSummary[]> {
      const qs = buildQueryString({
        limit: params.limit ?? STUDIO_CONFIG.defaultPageSize,
        offset: params.offset ?? 0,
      });
      const data = await requestJson(`/api/v1/workflows${qs}`, reqOpts);
      return parseWorkflowList(data);
    },

    async listRuns(
      params: ListRunsParams = {},
      reqOpts: RequestOptions = {},
    ): Promise<RunListItem[]> {
      const qs = buildQueryString({
        limit: params.limit ?? STUDIO_CONFIG.defaultPageSize,
        offset: params.offset ?? 0,
        status: params.status ?? null,
        workflow_name: params.workflowName ?? null,
      });
      const data = await requestJson(`/api/v1/runs${qs}`, reqOpts);
      return parseRunList(data);
    },
  };
}

export type StudioApiClient = ReturnType<typeof createApiClient>;
