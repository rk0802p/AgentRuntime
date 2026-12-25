import { describe, expect, it, vi } from "vitest";
import { buildAuthHeader, createApiClient, parseErrorResponse } from "@/lib/api/client";
import { StudioApiError, isAuthFailure, isNetworkUnavailable } from "@/lib/api/errors";

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return new Response(JSON.stringify(body), {
    status: 200,
    ...init,
    headers,
  });
}

describe("buildAuthHeader", () => {
  it("omits Authorization header when token is missing or blank", () => {
    expect(buildAuthHeader(null)).toEqual({});
    expect(buildAuthHeader(undefined)).toEqual({});
    expect(buildAuthHeader("   ")).toEqual({});
  });

  it("constructs Bearer Authorization header without echoing extra whitespace", () => {
    expect(buildAuthHeader("  test-token-1234567890  ")).toEqual({
      Authorization: "Bearer test-token-1234567890",
    });
  });
});

describe("parseErrorResponse", () => {
  it("parses the AgentRuntime error envelope", async () => {
    const res = jsonResponse(
      {
        error: {
          code: "INVALID_CREDENTIALS",
          message: "Invalid authentication credentials.",
          request_id: "req_abc123",
        },
      },
      { status: 401 },
    );
    const err = await parseErrorResponse(res);
    expect(err).toBeInstanceOf(StudioApiError);
    expect(err.kind).toBe("unauthorized");
    expect(err.status).toBe(401);
    expect(err.code).toBe("INVALID_CREDENTIALS");
    expect(err.message).toBe("Invalid authentication credentials.");
    expect(err.requestId).toBe("req_abc123");
    expect(isAuthFailure(err)).toBe(true);
  });

  it("maps 403 responses to forbidden error kind", async () => {
    const res = jsonResponse(
      {
        error: {
          code: "FORBIDDEN",
          message: "Insufficient role.",
          request_id: "req_forbid",
        },
      },
      { status: 403 },
    );
    const err = await parseErrorResponse(res);
    expect(err.kind).toBe("forbidden");
    expect(err.status).toBe(403);
    expect(isAuthFailure(err)).toBe(true);
  });

  it("handles non-JSON error responses safely", async () => {
    const res = new Response("Bad Gateway", {
      status: 502,
      statusText: "Bad Gateway",
      headers: { "Content-Type": "text/plain", "X-Request-ID": "req_gw" },
    });
    const err = await parseErrorResponse(res);
    expect(err.kind).toBe("http");
    expect(err.code).toBe("HTTP_502");
    expect(err.requestId).toBe("req_gw");
  });
});

describe("createApiClient", () => {
  it("issues GET requests with Bearer token and omits raw database_path", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      jsonResponse({
        version: "0.1.0",
        database_path: "C:\\secret\\local\\runtime.db",
        database_exists: true,
        read_only: false,
        is_open: true,
        owns_database: true,
        active_execution: false,
        max_concurrency: 4,
        policy_id: "default-deny",
        policy_version: "1.0.0",
        telemetry_enabled: false,
        dependencies: { cli: true, api: true, mcp: true, otel: true },
      }),
    );

    const client = createApiClient({
      getToken: () => "reader-token-1234567890",
      fetchImpl: fetchMock,
    });

    const status = await client.getRuntimeStatus();
    expect(status.version).toBe("0.1.0");
    expect(status.database_path_present).toBe(true);
    expect("database_path" in status).toBe(false);

    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/runtime/status");
    expect(init?.method).toBe("GET");
    expect(init?.credentials).toBe("omit");
    expect((init?.headers as Record<string, string>).Authorization).toBe(
      "Bearer reader-token-1234567890",
    );
  });

  it("does not send Authorization header for unauthenticated /health", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ status: "ok", version: "0.1.0" }));

    const client = createApiClient({
      getToken: () => "reader-token-1234567890",
      fetchImpl: fetchMock,
    });

    const health = await client.getHealth();
    expect(health).toEqual({ status: "ok", version: "0.1.0" });
    const [, init] = fetchMock.mock.calls[0] ?? [];
    expect((init?.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("rejects malformed workflow list responses instead of returning unsafe data", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(jsonResponse({ items: [] }));

    const client = createApiClient({ fetchImpl: fetchMock });
    await expect(client.listWorkflows()).rejects.toMatchObject({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
    });
  });

  it("maps HTML responses from misconfigured proxy to NON_JSON_RESPONSE", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response("<!doctype html><html></html>", {
        status: 200,
        headers: { "Content-Type": "text/html" },
      }),
    );

    const client = createApiClient({ fetchImpl: fetchMock });
    await expect(client.getHealth()).rejects.toMatchObject({
      kind: "malformed_response",
      code: "NON_JSON_RESPONSE",
    });
  });

  it("propagates network unavailability as typed StudioApiError", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValueOnce(new TypeError("Failed to fetch"));
    const client = createApiClient({ fetchImpl: fetchMock });
    try {
      await client.getHealth();
      expect.unreachable("should have thrown");
    } catch (err) {
      expect(isNetworkUnavailable(err)).toBe(true);
      expect(err).toMatchObject({ code: "RUNTIME_UNREACHABLE" });
    }
  });

  it("handles pre-aborted AbortSignal without invoking fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    const client = createApiClient({ fetchImpl: fetchMock });
    const controller = new AbortController();
    controller.abort();

    await expect(client.getHealth({ signal: controller.signal })).rejects.toMatchObject({
      kind: "aborted",
      code: "REQUEST_ABORTED",
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("encodes runs filter query parameters properly", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(jsonResponse([]));
    const client = createApiClient({ fetchImpl: fetchMock });

    await client.listRuns({
      limit: 10,
      offset: 20,
      status: "waiting_reconciliation",
      workflowName: "data_quality_agent",
    });

    const [url] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe(
      "/api/v1/runs?limit=10&offset=20&status=waiting_reconciliation&workflow_name=data_quality_agent",
    );
  });

  it("parses X-Total-Count headers strictly without fabricating invalid totals", async () => {
    const { parseTotalCountHeader } = await import("@/lib/api/client");
    expect(parseTotalCountHeader(new Headers({ "X-Total-Count": "42" }))).toBe(42);
    expect(parseTotalCountHeader(new Headers({ "X-Total-Count": "0" }))).toBe(0);
    expect(parseTotalCountHeader(new Headers())).toBeNull();
    expect(parseTotalCountHeader(new Headers({ "X-Total-Count": "-1" }))).toBeNull();
    expect(parseTotalCountHeader(new Headers({ "X-Total-Count": "12.5" }))).toBeNull();
    expect(parseTotalCountHeader(new Headers({ "X-Total-Count": "abc" }))).toBeNull();

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json", "X-Total-Count": "17" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json", "X-Total-Count": "bad" },
        }),
      );
    const client = createApiClient({ fetchImpl: fetchMock });

    const page1 = await client.listWorkflowsPage({ limit: 5, offset: 0, search: "alpha" });
    expect(page1).toEqual({ items: [], totalCount: 17 });
    const page2 = await client.listRunsPage({
      limit: 5,
      offset: 0,
      status: null,
      workflowName: null,
    });
    expect(page2).toEqual({ items: [], totalCount: null });
  });
});
