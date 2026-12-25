import { StudioApiError } from "./errors";
import type {
  ApprovalSummaryResponse,
  AttemptSummaryResponse,
  AuthMeResponse,
  CancelRunResponse,
  EventItemResponse,
  EventPageResponse,
  HealthResponse,
  OtelSpanLink,
  OtelSpanRecord,
  OutputRefSchema,
  PersistedMetricsSummary,
  ReplayResponse,
  RetryPolicySchema,
  RunAcceptedResponse,
  RunDetailResponse,
  RunListItem,
  RunMetricsResponse,
  RunTraceResponse,
  RunTraceSegment,
  RuntimeStatusRaw,
  SafeRuntimeStatus,
  StepDefinitionSchema,
  StepDependencySchema,
  StepSummaryResponse,
  ToolInventoryResponse,
  WorkflowDefinitionSchema,
  WorkflowDetailResponse,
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

// ---------------------------------------------------------------------------
// Stage 14B boundary validators
// ---------------------------------------------------------------------------

function assertNullableNumber(
  obj: Record<string, unknown>,
  key: string,
  context: string,
): number | null {
  const value = obj[key];
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: field '${key}' must be a finite number or null.`,
    });
  }
  return value;
}

function asStringArray(value: unknown, context: string): string[] {
  if (value === null || value === undefined) {
    return [];
  }
  if (!Array.isArray(value)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: expected string array.`,
    });
  }
  return value.map((item, idx) => {
    if (typeof item !== "string") {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected ${context}[${idx}]: expected string.`,
      });
    }
    return item;
  });
}

function parseStepDependency(raw: unknown, context: string): StepDependencySchema {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: expected dependency object.`,
    });
  }
  let when: StepDependencySchema["when"] = null;
  if (isRecord(raw.when)) {
    when = {
      output_key: assertString(raw.when, "output_key", `${context}.when`),
      operator: assertString(raw.when, "operator", `${context}.when`),
      value: raw.when.value,
    };
  }
  return {
    step_id: assertString(raw, "step_id", context),
    required_output: assertNullableString(raw, "required_output", context),
    ...(when !== null ? { when } : {}),
  };
}

function parseInputRefs(raw: unknown, context: string): Record<string, OutputRefSchema> {
  if (raw === null || raw === undefined) {
    return {};
  }
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: expected object.`,
    });
  }
  const out: Record<string, OutputRefSchema> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (!isRecord(v)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected ${context}.${k}: expected output ref object.`,
      });
    }
    out[k] = {
      step_id: assertString(v, "step_id", `${context}.${k}`),
      output_key: assertString(v, "output_key", `${context}.${k}`),
    };
  }
  return out;
}

function parseRetryPolicy(raw: unknown, context: string): RetryPolicySchema | null {
  if (raw === null || raw === undefined) {
    return null;
  }
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${context}: expected retry policy object.`,
    });
  }
  return {
    max_attempts: assertNumber(raw, "max_attempts", context),
    initial_delay_seconds: assertNumber(raw, "initial_delay_seconds", context),
    max_delay_seconds: assertNumber(raw, "max_delay_seconds", context),
    backoff_multiplier: assertNumber(raw, "backoff_multiplier", context),
    jitter_ratio: assertNumber(raw, "jitter_ratio", context),
    attempt_timeout_seconds: assertNullableNumber(raw, "attempt_timeout_seconds", context),
    operation_timeout_seconds: assertNullableNumber(raw, "operation_timeout_seconds", context),
    retryable_categories:
      raw.retryable_categories === null || raw.retryable_categories === undefined
        ? null
        : asStringArray(raw.retryable_categories, `${context}.retryable_categories`),
  };
}

function parseStepDefinition(raw: unknown, index: number): StepDefinitionSchema {
  const ctx = `definition.steps[${index}]`;
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${ctx}: expected step object.`,
    });
  }
  const depsRaw = raw.depends_on;
  const depends_on = Array.isArray(depsRaw)
    ? depsRaw.map((d, di) => parseStepDependency(d, `${ctx}.depends_on[${di}]`))
    : [];
  const inputsRaw = isRecord(raw.inputs) ? raw.inputs : {};
  return {
    id: assertString(raw, "id", ctx),
    type: assertString(raw, "type", ctx),
    description: typeof raw.description === "string" ? raw.description : "",
    function: assertNullableString(raw, "function", ctx),
    tool: assertNullableString(raw, "tool", ctx),
    provider: assertNullableString(raw, "provider", ctx),
    allowed_tools: asStringArray(raw.allowed_tools, `${ctx}.allowed_tools`),
    depends_on,
    inputs: inputsRaw,
    input_refs: parseInputRefs(raw.input_refs, `${ctx}.input_refs`),
    outputs: asStringArray(raw.outputs, `${ctx}.outputs`),
    ...(typeof raw.join_policy === "string" ? { join_policy: raw.join_policy } : {}),
    retry_policy: parseRetryPolicy(raw.retry_policy, `${ctx}.retry_policy`),
    timeout_seconds: assertNullableNumber(raw, "timeout_seconds", ctx),
    approval: typeof raw.approval === "string" ? raw.approval : "none",
  };
}

export function parseWorkflowDetail(raw: unknown): WorkflowDetailResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected workflow detail response: expected JSON object.",
    });
  }
  const defRaw = raw.definition;
  if (!isRecord(defRaw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected workflow detail response: field 'definition' must be an object.",
    });
  }
  if (!Array.isArray(defRaw.steps)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected workflow definition: field 'steps' must be an array.",
    });
  }
  const definition: WorkflowDefinitionSchema = {
    name: assertString(defRaw, "name", "definition"),
    version: assertString(defRaw, "version", "definition"),
    description: typeof defRaw.description === "string" ? defRaw.description : "",
    runtime: isRecord(defRaw.runtime)
      ? {
          max_concurrency: assertNumber(defRaw.runtime, "max_concurrency", "definition.runtime"),
          timeout_seconds: assertNumber(defRaw.runtime, "timeout_seconds", "definition.runtime"),
        }
      : null,
    budget: isRecord(defRaw.budget)
      ? {
          max_model_calls: assertNumber(defRaw.budget, "max_model_calls", "definition.budget"),
          max_tool_calls: assertNumber(defRaw.budget, "max_tool_calls", "definition.budget"),
          max_agent_iterations: assertNumber(
            defRaw.budget,
            "max_agent_iterations",
            "definition.budget",
          ),
          max_total_tokens: assertNullableNumber(
            defRaw.budget,
            "max_total_tokens",
            "definition.budget",
          ),
          max_tool_output_bytes: assertNumber(
            defRaw.budget,
            "max_tool_output_bytes",
            "definition.budget",
          ),
        }
      : null,
    steps: defRaw.steps.map((step, i) => parseStepDefinition(step, i)),
    metadata: isRecord(defRaw.metadata) ? defRaw.metadata : {},
  };

  return {
    workflow_version_id: assertString(raw, "workflow_version_id", "workflow detail"),
    name: assertString(raw, "name", "workflow detail"),
    version: assertString(raw, "version", "workflow detail"),
    definition_hash: assertString(raw, "definition_hash", "workflow detail"),
    created_at: assertString(raw, "created_at", "workflow detail"),
    definition,
  };
}

function parseStepSummary(raw: unknown, index: number): StepSummaryResponse {
  const ctx = `steps[${index}]`;
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected ${ctx}: expected object.`,
    });
  }
  return {
    step_id: assertString(raw, "step_id", ctx),
    step_run_id: assertString(raw, "step_run_id", ctx),
    logical_operation_id: assertString(raw, "logical_operation_id", ctx),
    status: assertString(raw, "status", ctx),
    attempt_count: assertNumber(raw, "attempt_count", ctx),
    depends_on: asStringArray(raw.depends_on, `${ctx}.depends_on`),
    output: isRecord(raw.output) ? raw.output : null,
    error_code: assertNullableString(raw, "error_code", ctx),
    error_message: assertNullableString(raw, "error_message", ctx),
  };
}

export function parseStepList(raw: unknown): StepSummaryResponse[] {
  if (!Array.isArray(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected step list response: expected JSON array.",
    });
  }
  return raw.map((item, i) => parseStepSummary(item, i));
}

export function parseAttemptList(raw: unknown): AttemptSummaryResponse[] {
  if (!Array.isArray(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected attempt list response: expected JSON array.",
    });
  }
  return raw.map((item, i) => {
    const ctx = `attempts[${i}]`;
    if (!isRecord(item)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected ${ctx}: expected object.`,
      });
    }
    return {
      attempt_id: assertString(item, "attempt_id", ctx),
      step_run_id: assertString(item, "step_run_id", ctx),
      step_id: assertString(item, "step_id", ctx),
      logical_operation_id: assertString(item, "logical_operation_id", ctx),
      attempt_number: assertNumber(item, "attempt_number", ctx),
      status: assertString(item, "status", ctx),
      started_at: assertString(item, "started_at", ctx),
      finished_at: assertNullableString(item, "finished_at", ctx),
      error_code: assertNullableString(item, "error_code", ctx),
      error_message: assertNullableString(item, "error_message", ctx),
    };
  });
}

export function parseRunDetail(raw: unknown): RunDetailResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected run detail response: expected JSON object.",
    });
  }
  if (!Array.isArray(raw.steps)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected run detail response: field 'steps' must be an array.",
    });
  }
  return {
    run_id: assertString(raw, "run_id", "run detail"),
    status: assertString(raw, "status", "run detail"),
    workflow_version_id: assertString(raw, "workflow_version_id", "run detail"),
    workflow_name: assertString(raw, "workflow_name", "run detail"),
    workflow_version: assertString(raw, "workflow_version", "run detail"),
    workflow_hash: assertString(raw, "workflow_hash", "run detail"),
    correlation_id: assertString(raw, "correlation_id", "run detail"),
    steps: raw.steps.map((s, i) => parseStepSummary(s, i)),
    attempt_count: assertNumber(raw, "attempt_count", "run detail"),
    event_count: assertNumber(raw, "event_count", "run detail"),
    terminal_error_code: assertNullableString(raw, "terminal_error_code", "run detail"),
    terminal_error_message: assertNullableString(raw, "terminal_error_message", "run detail"),
  };
}

export function parseEventPage(raw: unknown): EventPageResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected event page response: expected JSON object.",
    });
  }
  if (!Array.isArray(raw.events)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected event page response: field 'events' must be an array.",
    });
  }
  const events: EventItemResponse[] = raw.events.map((ev, i) => {
    const ctx = `events[${i}]`;
    if (!isRecord(ev)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected ${ctx}: expected object.`,
      });
    }
    return {
      event_id: assertString(ev, "event_id", ctx),
      sequence: assertNumber(ev, "sequence", ctx),
      event_type: assertString(ev, "event_type", ctx),
      step_id: assertNullableString(ev, "step_id", ctx),
      attempt_id: assertNullableString(ev, "attempt_id", ctx),
      timestamp: assertString(ev, "timestamp", ctx),
      payload: isRecord(ev.payload) ? ev.payload : {},
    };
  });
  return {
    run_id: assertString(raw, "run_id", "event page"),
    total_matching: assertNumber(raw, "total_matching", "event page"),
    offset: assertNumber(raw, "offset", "event page"),
    limit: assertNumber(raw, "limit", "event page"),
    events,
  };
}

export function parseRunTrace(raw: unknown): RunTraceResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected run trace response: expected JSON object.",
    });
  }
  const segmentsRaw = Array.isArray(raw.trace_segments) ? raw.trace_segments : [];
  const trace_segments: RunTraceSegment[] = segmentsRaw.map((seg, i) => {
    const ctx = `trace_segments[${i}]`;
    if (!isRecord(seg)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected ${ctx}: expected object.`,
      });
    }
    return {
      segment_id: assertString(seg, "segment_id", ctx),
      run_id: assertString(seg, "run_id", ctx),
      segment_index: assertNumber(seg, "segment_index", ctx),
      trace_id: assertString(seg, "trace_id", ctx),
      root_span_id: assertString(seg, "root_span_id", ctx),
      is_resumed: assertBoolean(seg, "is_resumed", ctx),
      recording_policy: assertString(seg, "recording_policy", ctx),
      created_at: assertString(seg, "created_at", ctx),
    };
  });
  return {
    run_id: assertString(raw, "run_id", "run trace"),
    correlation_id: assertString(raw, "correlation_id", "run trace"),
    workflow_name: assertString(raw, "workflow_name", "run trace"),
    workflow_version: assertString(raw, "workflow_version", "run trace"),
    status: assertString(raw, "status", "run trace"),
    trace_segments,
    event_count: assertNumber(raw, "event_count", "run trace"),
  };
}

export function parseRunMetrics(raw: unknown): RunMetricsResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected run metrics response: expected JSON object.",
    });
  }
  return {
    run_id: assertString(raw, "run_id", "run metrics"),
    status: assertString(raw, "status", "run metrics"),
    step_count: assertNumber(raw, "step_count", "run metrics"),
    attempt_count: assertNumber(raw, "attempt_count", "run metrics"),
    event_count: assertNumber(raw, "event_count", "run metrics"),
    model_calls: assertNumber(raw, "model_calls", "run metrics"),
    tool_requests: assertNumber(raw, "tool_requests", "run metrics"),
    approval_count: assertNumber(raw, "approval_count", "run metrics"),
    ledger_entries: assertNumber(raw, "ledger_entries", "run metrics"),
    reported_prompt_tokens: assertNumber(raw, "reported_prompt_tokens", "run metrics"),
    reported_completion_tokens: assertNumber(raw, "reported_completion_tokens", "run metrics"),
    reported_total_tokens: assertNumber(raw, "reported_total_tokens", "run metrics"),
    unknown_token_usage_calls: assertNumber(raw, "unknown_token_usage_calls", "run metrics"),
    trace_segment_count: assertNumber(raw, "trace_segment_count", "run metrics"),
  };
}

function asNsString(value: unknown): string {
  if (typeof value === "string" && /^\d+$/.test(value)) {
    return value;
  }
  // Reject unsafe JavaScript numbers (e.g. > MAX_SAFE_INTEGER) instead of silently rounding.
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) {
    return value.toString();
  }
  return "";
}

/**
 * Parse a JSONL file produced by AgentRuntime's LocalJsonSpanExporter.
 * Keeps large nanosecond epoch timestamps as decimal strings so BigInt
 * subtraction avoids IEEE-754 floating-point precision loss.
 */
export function parseOtelSpansJsonl(text: string): {
  spans: OtelSpanRecord[];
  invalidLines: number;
} {
  const lines = text.split(/\r?\n/);
  const spans: OtelSpanRecord[] = [];
  let invalidLines = 0;

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) continue;
    try {
      // Preserve integer nanosecond precision before JSON.parse coerces to float64.
      const safeLine = line.replace(
        /"(start_time_ns|end_time_ns)"\s*:\s*(\d+)(?=[\s,}])/g,
        '"$1":"$2"',
      );
      const parsed: unknown = JSON.parse(safeLine);
      if (!isRecord(parsed)) {
        invalidLines += 1;
        continue;
      }
      if (
        typeof parsed.trace_id !== "string" ||
        typeof parsed.span_id !== "string" ||
        typeof parsed.name !== "string"
      ) {
        invalidLines += 1;
        continue;
      }
      const links: OtelSpanLink[] = [];
      if (Array.isArray(parsed.links)) {
        for (const l of parsed.links) {
          if (isRecord(l) && typeof l.trace_id === "string" && typeof l.span_id === "string") {
            links.push({ trace_id: l.trace_id, span_id: l.span_id });
          }
        }
      }
      spans.push({
        trace_id: parsed.trace_id,
        span_id: parsed.span_id,
        parent_span_id: typeof parsed.parent_span_id === "string" ? parsed.parent_span_id : null,
        name: parsed.name,
        start_time_ns: asNsString(parsed.start_time_ns),
        end_time_ns: asNsString(parsed.end_time_ns),
        duration_ms:
          typeof parsed.duration_ms === "number" && Number.isFinite(parsed.duration_ms)
            ? parsed.duration_ms
            : null,
        status: typeof parsed.status === "string" ? parsed.status : "UNSET",
        status_description:
          typeof parsed.status_description === "string" ? parsed.status_description : null,
        attributes: isRecord(parsed.attributes) ? parsed.attributes : {},
        links,
      });
    } catch {
      invalidLines += 1;
    }
  }

  return { spans, invalidLines };
}

// ---------------------------------------------------------------------------
// Stage 14C boundary validators
// ---------------------------------------------------------------------------

export function parseAuthMe(raw: unknown): AuthMeResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected auth/me response: expected JSON object.",
    });
  }
  const role = assertString(raw, "role", "auth/me");
  if (role !== "reader" && role !== "executor" && role !== "operator") {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: `Unexpected auth/me role '${role}'.`,
    });
  }
  return {
    actor_id: assertString(raw, "actor_id", "auth/me"),
    role,
    capabilities: asStringArray(raw.capabilities, "auth/me.capabilities"),
  };
}

export function parseApprovalSummary(raw: unknown): ApprovalSummaryResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected approval response: expected JSON object.",
    });
  }
  return {
    approval_id: assertString(raw, "approval_id", "approval"),
    run_id: assertString(raw, "run_id", "approval"),
    step_run_id: assertString(raw, "step_run_id", "approval"),
    step_id: assertNullableString(raw, "step_id", "approval"),
    logical_operation_id: assertString(raw, "logical_operation_id", "approval"),
    tool_name: assertString(raw, "tool_name", "approval"),
    tool_version: assertString(raw, "tool_version", "approval"),
    argument_hash: assertString(raw, "argument_hash", "approval"),
    arguments_redacted: isRecord(raw.arguments_redacted) ? raw.arguments_redacted : {},
    policy_id: assertString(raw, "policy_id", "approval"),
    policy_version: assertString(raw, "policy_version", "approval"),
    status: assertString(raw, "status", "approval"),
    reason: assertString(raw, "reason", "approval"),
    requested_at: assertNullableString(raw, "requested_at", "approval"),
    expires_at: assertString(raw, "expires_at", "approval"),
    decided_at: assertNullableString(raw, "decided_at", "approval"),
    decided_by: assertNullableString(raw, "decided_by", "approval"),
    decision_note: assertNullableString(raw, "decision_note", "approval"),
  };
}

export function parseApprovalList(raw: unknown): ApprovalSummaryResponse[] {
  if (!Array.isArray(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected approval list response: expected JSON array.",
    });
  }
  return raw.map((item) => parseApprovalSummary(item));
}

export function parseRunAccepted(raw: unknown): RunAcceptedResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected run accepted response: expected JSON object.",
    });
  }
  return {
    run_id: assertString(raw, "run_id", "run accepted"),
    status: assertString(raw, "status", "run accepted"),
    workflow_version_id: assertString(raw, "workflow_version_id", "run accepted"),
    deduplicated: assertBoolean(raw, "deduplicated", "run accepted"),
  };
}

export function parseCancelRunResponse(raw: unknown): CancelRunResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected cancel run response: expected JSON object.",
    });
  }
  return {
    run_id: assertString(raw, "run_id", "cancel run"),
    cancellation_requested: assertBoolean(raw, "cancellation_requested", "cancel run"),
    reason: assertString(raw, "reason", "cancel run"),
  };
}

export function parseReplayResponse(raw: unknown): ReplayResponse {
  if (!isRecord(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected replay response: expected JSON object.",
    });
  }
  return {
    run_id: assertString(raw, "run_id", "replay"),
    workflow_name: assertString(raw, "workflow_name", "replay"),
    workflow_version: assertString(raw, "workflow_version", "replay"),
    mode: assertString(raw, "mode", "replay"),
    verification_status: assertString(raw, "verification_status", "replay"),
    events_processed: assertNumber(raw, "events_processed", "replay"),
    recorded_model_calls: assertNumber(raw, "recorded_model_calls", "replay"),
    recorded_tool_calls: assertNumber(raw, "recorded_tool_calls", "replay"),
    live_model_calls: assertNumber(raw, "live_model_calls", "replay"),
    live_tool_calls: assertNumber(raw, "live_tool_calls", "replay"),
    mcp_connections: assertNumber(raw, "mcp_connections", "replay"),
    state_matches: assertBoolean(raw, "state_matches", "replay"),
    missing_records: asStringArray(raw.missing_records, "replay.missing_records"),
    inconsistencies: asStringArray(raw.inconsistencies, "replay.inconsistencies"),
  };
}

export function parseToolInventory(raw: unknown): ToolInventoryResponse[] {
  if (!Array.isArray(raw)) {
    throw new StudioApiError({
      kind: "malformed_response",
      code: "MALFORMED_RESPONSE",
      message: "Unexpected tool inventory response: expected JSON array.",
    });
  }
  return raw.map((item, i) => {
    const ctx = `tools[${i}]`;
    if (!isRecord(item)) {
      throw new StudioApiError({
        kind: "malformed_response",
        code: "MALFORMED_RESPONSE",
        message: `Unexpected ${ctx}: expected object.`,
      });
    }
    return {
      name: assertString(item, "name", ctx),
      kind: assertString(item, "kind", ctx),
      version: assertString(item, "version", ctx),
      side_effect_category: assertString(item, "side_effect_category", ctx),
      requires_approval: assertBoolean(item, "requires_approval", ctx),
      description: typeof item.description === "string" ? item.description : "",
    };
  });
}
