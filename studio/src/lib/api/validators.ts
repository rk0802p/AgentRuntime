import { StudioApiError } from "./errors";
import type {
  HealthResponse,
  PersistedMetricsSummary,
  RunListItem,
  RuntimeStatusRaw,
  SafeRuntimeStatus,
  WorkflowSummary,
} from "@/types/api";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function assertString(obj: Record<string, unknown>, key: string, context: string): string {
  const value = obj[key];
  if (typeof value !== "string") {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: field '${key}' must be a string.`,
    });
  }
  return value;
}

function assertBoolean(obj: Record<string, unknown>, key: string, context: string): boolean {
  const value = obj[key];
  if (typeof value !== "boolean") {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: field '${key}' must be a boolean.`,
    });
  }
  return value;
}

function assertNumber(obj: Record<string, unknown>, key: string, context: string): number {
  const value = obj[key];
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: field '${key}' must be a finite number.`,
    });
  }
  return value;
}

function assertNullableString(
  obj: Record<string, unknown>,
  key: string,
  context: string,
): string | null {
  const value = obj[key];
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string") {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: field '${key}' must be a string or null.`,
    });
  }
  return value;
}

export function parseHealthResponse(raw: unknown): HealthResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected health response: expected JSON object.",
    });
  }
  const status = assertString(raw, "status", "health response");
  const version = assertString(raw, "version", "health response");
  if (status !== "ok") {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected health status '${status}'.`,
    });
  }
  return { status: "ok", version };
}

export function parseRuntimeStatus(raw: unknown): SafeRuntimeStatus {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected runtime status response: expected JSON object.",
    });
  }
  const depsRaw = raw.dependencies;
  if (!isRecord(depsRaw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected runtime status response: field 'dependencies' must be an object.",
    });
  }
  const dependencies: RuntimeStatusRaw["dependencies"] = {
    cli: Boolean(depsRaw.cli),
    api: Boolean(depsRaw.api),
    mcp: Boolean(depsRaw.mcp),
    otel: Boolean(depsRaw.otel),
  };
  const databasePath = assertString(raw, "database_path", "runtime status");
  // Deliberately omit raw absolute database_path from the returned UI object.
  return {
    version: assertString(raw, "version", "runtime status"),
    database_exists: assertBoolean(raw, "database_exists", "runtime status"),
    database_path_present: databasePath.trim().length > 0,
    read_only: assertBoolean(raw, "read_only", "runtime status"),
    is_open: assertBoolean(raw, "is_open", "runtime status"),
    owns_database: assertBoolean(raw, "owns_database", "runtime status"),
    active_execution: assertBoolean(raw, "active_execution", "runtime status"),
    max_concurrency: assertNumber(raw, "max_concurrency", "runtime status"),
    policy_id: assertString(raw, "policy_id", "runtime status"),
    policy_version: assertString(raw, "policy_version", "runtime status"),
    telemetry_enabled: assertBoolean(raw, "telemetry_enabled", "runtime status"),
    dependencies,
  };
}

export function parseWorkflowList(raw: unknown): WorkflowSummary[] {
  if (!Array.isArray(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected workflow list response: expected JSON array.",
    });
  }
  return raw.map((item, index) => {
    if (!isRecord(item)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected workflow item at index ${index}.`,
      });
    }
    return {
      workflow_version_id: assertString(item, "workflow_version_id", `workflow[${index}]`),
      name: assertString(item, "name", `workflow[${index}]`),
      version: assertString(item, "version", `workflow[${index}]`),
      definition_hash: assertString(item, "definition_hash", `workflow[${index}]`),
      step_count: assertNumber(item, "step_count", `workflow[${index}]`),
      created_at: assertString(item, "created_at", `workflow[${index}]`),
    };
  });
}

export function parseRunList(raw: unknown): RunListItem[] {
  if (!Array.isArray(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected run list response: expected JSON array.",
    });
  }
  return raw.map((item, index) => {
    if (!isRecord(item)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected run item at index ${index}.`,
      });
    }
    return {
      run_id: assertString(item, "run_id", `run[${index}]`),
      workflow_version_id: assertString(item, "workflow_version_id", `run[${index}]`),
      workflow_name: assertString(item, "workflow_name", `run[${index}]`),
      workflow_version: assertString(item, "workflow_version", `run[${index}]`),
      workflow_hash: assertString(item, "workflow_hash", `run[${index}]`),
      status: assertString(item, "status", `run[${index}]`),
      created_at: assertString(item, "created_at", `run[${index}]`),
      updated_at: assertString(item, "updated_at", `run[${index}]`),
      started_at: assertNullableString(item, "started_at", `run[${index}]`),
      finished_at: assertNullableString(item, "finished_at", `run[${index}]`),
      error_code: assertNullableString(item, "error_code", `run[${index}]`),
    };
  });
}

export function parseMetricsSummary(raw: unknown): PersistedMetricsSummary {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected metrics response: expected JSON object.",
    });
  }
  const completionRate = raw.completion_rate;
  if (
    completionRate !== null &&
    (typeof completionRate !== "number" || !Number.isFinite(completionRate))
  ) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected metrics response: 'completion_rate' must be a number or null.",
    });
  }
  return {
    runs_created: assertNumber(raw, "runs_created", "metrics"),
    terminal_runs: assertNumber(raw, "terminal_runs", "metrics"),
    successful_runs: assertNumber(raw, "successful_runs", "metrics"),
    failed_runs: assertNumber(raw, "failed_runs", "metrics"),
    cancelled_runs: assertNumber(raw, "cancelled_runs", "metrics"),
    runs_waiting_approval: assertNumber(raw, "runs_waiting_approval", "metrics"),
    runs_waiting_reconciliation: assertNumber(raw, "runs_waiting_reconciliation", "metrics"),
    completion_rate: completionRate,
    total_attempts: assertNumber(raw, "total_attempts", "metrics"),
    retried_operations: assertNumber(raw, "retried_operations", "metrics"),
    unknown_external_outcomes: assertNumber(raw, "unknown_external_outcomes", "metrics"),
    model_dispatch_attempts: assertNumber(raw, "model_dispatch_attempts", "metrics"),
    logical_model_decisions: assertNumber(raw, "logical_model_decisions", "metrics"),
    tool_dispatch_attempts: assertNumber(raw, "tool_dispatch_attempts", "metrics"),
    logical_tool_operations: assertNumber(raw, "logical_tool_operations", "metrics"),
    reported_prompt_tokens: assertNumber(raw, "reported_prompt_tokens", "metrics"),
    reported_completion_tokens: assertNumber(raw, "reported_completion_tokens", "metrics"),
    reported_total_tokens: assertNumber(raw, "reported_total_tokens", "metrics"),
    unknown_token_usage_calls: assertNumber(raw, "unknown_token_usage_calls", "metrics"),
    allowed_operations: assertNumber(raw, "allowed_operations", "metrics"),
    denied_operations: assertNumber(raw, "denied_operations", "metrics"),
    approval_requests: assertNumber(raw, "approval_requests", "metrics"),
    approved_decisions: assertNumber(raw, "approved_decisions", "metrics"),
    rejected_decisions: assertNumber(raw, "rejected_decisions", "metrics"),
    expired_approvals: assertNumber(raw, "expired_approvals", "metrics"),
  };
}
