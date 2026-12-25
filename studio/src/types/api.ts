/**
 * TypeScript mirrors of AgentRuntime REST API contracts
 * (src/agentruntime/api/schemas.py and src/agentruntime/observability/metrics.py).
 *
 * NOTE: TypeScript types exist only at compile time and do not validate runtime
 * network payloads. Critical shapes are validated in src/lib/api/validators.ts.
 */

export interface ApiErrorBody {
  code: string;
  message: string;
  request_id: string;
}

export interface ApiErrorEnvelope {
  error: ApiErrorBody;
}

export interface HealthResponse {
  status: "ok";
  version: string;
}

export interface DatabaseIntegrityResponse {
  ok: boolean;
  integrity_messages: string[];
  foreign_key_violations: Array<{
    table: string;
    rowid: number;
    parent: string;
    fkid: number;
  }>;
}

export interface RuntimeStatusRaw {
  version: string;
  database_path: string;
  database_exists: boolean;
  read_only: boolean;
  is_open: boolean;
  owns_database: boolean;
  active_execution: boolean;
  max_concurrency: number;
  policy_id: string;
  policy_version: string;
  telemetry_enabled: boolean;
  dependencies: {
    cli: boolean;
    api: boolean;
    mcp: boolean;
    otel: boolean;
    [key: string]: boolean;
  };
}

/**
 * UI-safe projection of RuntimeStatusRaw with raw absolute database_path omitted.
 */
export type SafeRuntimeStatus = Omit<RuntimeStatusRaw, "database_path"> & {
  database_path_present: boolean;
};

export interface WorkflowSummary {
  workflow_version_id: string;
  name: string;
  version: string;
  definition_hash: string;
  step_count: number;
  created_at: string;
}

export type KnownRunStatus =
  | "pending"
  | "running"
  | "waiting_approval"
  | "waiting_retry"
  | "waiting_reconciliation"
  | "cancelling"
  | "succeeded"
  | "failed"
  | "cancelled";

export interface RunListItem {
  run_id: string;
  workflow_version_id: string;
  workflow_name: string;
  workflow_version: string;
  workflow_hash: string;
  status: string;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  error_code: string | null;
}

export interface PersistedMetricsSummary {
  runs_created: number;
  terminal_runs: number;
  successful_runs: number;
  failed_runs: number;
  cancelled_runs: number;
  runs_waiting_approval: number;
  runs_waiting_reconciliation: number;
  completion_rate: number | null;
  total_attempts: number;
  retried_operations: number;
  unknown_external_outcomes: number;
  model_dispatch_attempts: number;
  logical_model_decisions: number;
  tool_dispatch_attempts: number;
  logical_tool_operations: number;
  reported_prompt_tokens: number;
  reported_completion_tokens: number;
  reported_total_tokens: number;
  unknown_token_usage_calls: number;
  allowed_operations: number;
  denied_operations: number;
  approval_requests: number;
  approved_decisions: number;
  rejected_decisions: number;
  expired_approvals: number;
}

// ---------------------------------------------------------------------------
// Stage 14B — Workflow detail, execution inspection, events & observability
// ---------------------------------------------------------------------------

export interface BranchConditionSchema {
  output_key: string;
  operator: string;
  value?: unknown;
}

export interface StepDependencySchema {
  step_id: string;
  required_output: string | null;
  when?: BranchConditionSchema | null;
}

export interface OutputRefSchema {
  step_id: string;
  output_key: string;
}

export interface RetryPolicySchema {
  max_attempts: number;
  initial_delay_seconds: number;
  max_delay_seconds: number;
  backoff_multiplier: number;
  jitter_ratio: number;
  attempt_timeout_seconds: number | null;
  operation_timeout_seconds: number | null;
  retryable_categories: string[] | null;
}

export interface StepDefinitionSchema {
  id: string;
  type: string;
  description: string;
  function: string | null;
  tool: string | null;
  provider: string | null;
  allowed_tools: string[];
  depends_on: StepDependencySchema[];
  inputs: Record<string, unknown>;
  input_refs: Record<string, OutputRefSchema>;
  outputs: string[];
  join_policy?: string;
  retry_policy: RetryPolicySchema | null;
  timeout_seconds: number | null;
  approval: string;
}

export interface WorkflowDefinitionSchema {
  name: string;
  version: string;
  description: string;
  runtime: {
    max_concurrency: number;
    timeout_seconds: number;
  } | null;
  budget: {
    max_model_calls: number;
    max_tool_calls: number;
    max_agent_iterations: number;
    max_total_tokens: number | null;
    max_tool_output_bytes: number;
  } | null;
  steps: StepDefinitionSchema[];
  metadata: Record<string, unknown>;
}

export interface WorkflowDetailResponse {
  workflow_version_id: string;
  name: string;
  version: string;
  definition_hash: string;
  created_at: string;
  definition: WorkflowDefinitionSchema;
}

export type KnownStepStatus =
  | "pending"
  | "ready"
  | "running"
  | "waiting_retry"
  | "waiting_approval"
  | "unknown_outcome"
  | "succeeded"
  | "failed"
  | "skipped"
  | "cancelled";

export interface StepSummaryResponse {
  step_id: string;
  step_run_id: string;
  logical_operation_id: string;
  status: string;
  attempt_count: number;
  depends_on: string[];
  output: Record<string, unknown> | null;
  error_code: string | null;
  error_message: string | null;
}

export interface AttemptSummaryResponse {
  attempt_id: string;
  step_run_id: string;
  step_id: string;
  logical_operation_id: string;
  attempt_number: number;
  status: string;
  started_at: string;
  finished_at: string | null;
  error_code: string | null;
  error_message: string | null;
}

export interface RunDetailResponse {
  run_id: string;
  status: string;
  workflow_version_id: string;
  workflow_name: string;
  workflow_version: string;
  workflow_hash: string;
  correlation_id: string;
  steps: StepSummaryResponse[];
  attempt_count: number;
  event_count: number;
  terminal_error_code: string | null;
  terminal_error_message: string | null;
}

export interface EventItemResponse {
  event_id: string;
  sequence: number;
  event_type: string;
  step_id: string | null;
  attempt_id: string | null;
  timestamp: string;
  payload: Record<string, unknown>;
}

export interface EventPageResponse {
  run_id: string;
  total_matching: number;
  offset: number;
  limit: number;
  events: EventItemResponse[];
}

export interface RunTraceSegment {
  segment_id: string;
  run_id: string;
  segment_index: number;
  trace_id: string;
  root_span_id: string;
  is_resumed: boolean;
  recording_policy: string;
  created_at: string;
}

export interface RunTraceResponse {
  run_id: string;
  correlation_id: string;
  workflow_name: string;
  workflow_version: string;
  status: string;
  trace_segments: RunTraceSegment[];
  event_count: number;
}

export interface RunMetricsResponse {
  run_id: string;
  status: string;
  step_count: number;
  attempt_count: number;
  event_count: number;
  model_calls: number;
  tool_requests: number;
  approval_count: number;
  ledger_entries: number;
  reported_prompt_tokens: number;
  reported_completion_tokens: number;
  reported_total_tokens: number;
  unknown_token_usage_calls: number;
  trace_segment_count: number;
}

export interface OtelSpanLink {
  trace_id: string;
  span_id: string;
}

export interface OtelSpanRecord {
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  name: string;
  start_time_ns: string;
  end_time_ns: string;
  duration_ms: number | null;
  status: string;
  status_description: string | null;
  attributes: Record<string, unknown>;
  links: OtelSpanLink[];
}

// ---------------------------------------------------------------------------
// Stage 14C — Auth identity, approvals, operational controls, replay & tools
// ---------------------------------------------------------------------------

export type ApiRoleName = "reader" | "executor" | "operator";

export interface AuthMeResponse {
  actor_id: string;
  role: ApiRoleName;
  capabilities: string[];
}

export type KnownApprovalStatus = "requested" | "approved" | "rejected" | "expired" | "cancelled";

export interface ApprovalSummaryResponse {
  approval_id: string;
  run_id: string;
  step_run_id: string;
  step_id: string | null;
  logical_operation_id: string;
  tool_name: string;
  tool_version: string;
  argument_hash: string;
  arguments_redacted: Record<string, unknown>;
  policy_id: string;
  policy_version: string;
  status: string;
  reason: string;
  requested_at: string | null;
  expires_at: string;
  decided_at: string | null;
  decided_by: string | null;
  decision_note: string | null;
}

export interface ApprovalDecisionRequest {
  decision: "approve" | "reject";
  note?: string | null;
}

export interface RunSubmitRequest {
  workflow_version_id: string;
  inputs: Record<string, unknown>;
  idempotency_key?: string | null;
  execute_now?: boolean;
}

export interface RunAcceptedResponse {
  run_id: string;
  status: string;
  workflow_version_id: string;
  deduplicated: boolean;
}

export interface CancelRunRequest {
  reason?: string;
}

export interface CancelRunResponse {
  run_id: string;
  cancellation_requested: boolean;
  reason: string;
}

export interface ReplayRequest {
  mode: "metadata_only" | "full_structured";
}

export interface ReplayResponse {
  run_id: string;
  workflow_name: string;
  workflow_version: string;
  mode: string;
  verification_status: string;
  events_processed: number;
  recorded_model_calls: number;
  recorded_tool_calls: number;
  live_model_calls: number;
  live_tool_calls: number;
  mcp_connections: number;
  state_matches: boolean;
  missing_records: string[];
  inconsistencies: string[];
}

export interface ToolInventoryResponse {
  name: string;
  kind: string;
  version: string;
  side_effect_category: string;
  requires_approval: boolean;
  description: string;
}
