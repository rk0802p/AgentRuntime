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
