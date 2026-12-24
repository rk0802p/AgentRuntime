export type StatusTone = "success" | "warning" | "danger" | "info" | "reconcile" | "neutral";

export interface StatusMeta {
  label: string;
  tone: StatusTone;
  isActive: boolean;
  isUnknown: boolean;
}

const RUN_STATUS_MAP: Record<string, StatusMeta> = {
  pending: { label: "Pending", tone: "neutral", isActive: true, isUnknown: false },
  running: { label: "Running", tone: "info", isActive: true, isUnknown: false },
  waiting_approval: {
    label: "Waiting Approval",
    tone: "warning",
    isActive: true,
    isUnknown: false,
  },
  waiting_retry: { label: "Waiting Retry", tone: "warning", isActive: true, isUnknown: false },
  waiting_reconciliation: {
    label: "Waiting Reconciliation",
    tone: "reconcile",
    isActive: true,
    isUnknown: false,
  },
  cancelling: { label: "Cancelling", tone: "warning", isActive: true, isUnknown: false },
  succeeded: { label: "Succeeded", tone: "success", isActive: false, isUnknown: false },
  failed: { label: "Failed", tone: "danger", isActive: false, isUnknown: false },
  cancelled: { label: "Cancelled", tone: "neutral", isActive: false, isUnknown: false },
};

export const KNOWN_RUN_STATUS_OPTIONS = Object.entries(RUN_STATUS_MAP).map(([value, meta]) => ({
  value,
  label: meta.label,
}));

/**
 * Map a backend RunStatus string to UI metadata.
 * Unknown future statuses never crash and never render as success.
 */
export function getRunStatusMeta(status: string): StatusMeta {
  const known = RUN_STATUS_MAP[status];
  if (known) {
    return known;
  }
  return {
    label: status ? `Unknown (${status})` : "Unknown",
    tone: "neutral",
    isActive: false,
    isUnknown: true,
  };
}

export function formatTimestamp(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
    timeZoneName: "short",
  }).format(date);
}

/**
 * Compute execution duration only when both start and finish timestamps exist.
 * Incomplete runs never receive a fabricated completion duration.
 */
export function formatDuration(
  startedAt: string | null | undefined,
  finishedAt: string | null | undefined,
): string {
  if (!startedAt || !finishedAt) {
    return "—";
  }
  const start = new Date(startedAt).getTime();
  const end = new Date(finishedAt).getTime();
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) {
    return "—";
  }
  const ms = end - start;
  if (ms < 1000) {
    return `${ms} ms`;
  }
  const totalSeconds = ms / 1000;
  if (totalSeconds < 60) {
    return `${totalSeconds.toFixed(totalSeconds < 10 ? 2 : 1)} s`;
  }
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = Math.floor(totalSeconds % 60);
  return `${minutes}m ${seconds}s`;
}

export function shortenId(value: string, head = 8, tail = 4): string {
  if (value.length <= head + tail + 3) {
    return value;
  }
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function formatPercent(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) {
    return "—";
  }
  return `${(ratio * 100).toFixed(1)}%`;
}

// ---------------------------------------------------------------------------
// Stage 14B — Step statuses, event categories, trace & attempt helpers
// ---------------------------------------------------------------------------

const STEP_STATUS_MAP: Record<string, StatusMeta> = {
  pending: { label: "Pending", tone: "neutral", isActive: false, isUnknown: false },
  ready: { label: "Ready", tone: "info", isActive: true, isUnknown: false },
  running: { label: "Running", tone: "info", isActive: true, isUnknown: false },
  waiting_retry: { label: "Waiting Retry", tone: "warning", isActive: true, isUnknown: false },
  waiting_approval: {
    label: "Waiting Approval",
    tone: "warning",
    isActive: true,
    isUnknown: false,
  },
  unknown_outcome: {
    label: "Unknown Outcome",
    tone: "reconcile",
    isActive: true,
    isUnknown: false,
  },
  succeeded: { label: "Succeeded", tone: "success", isActive: false, isUnknown: false },
  failed: { label: "Failed", tone: "danger", isActive: false, isUnknown: false },
  skipped: { label: "Skipped", tone: "neutral", isActive: false, isUnknown: false },
  cancelled: { label: "Cancelled", tone: "neutral", isActive: false, isUnknown: false },
};

/**
 * Map a backend StepStatus string to UI metadata.
 * Unknown future statuses never crash and never render as success.
 */
export function getStepStatusMeta(status: string): StatusMeta {
  const known = STEP_STATUS_MAP[status];
  if (known) {
    return known;
  }
  return {
    label: status ? `Unknown (${status})` : "Unknown",
    tone: "neutral",
    isActive: false,
    isUnknown: true,
  };
}

export type EventCategory =
  | "run"
  | "step"
  | "model"
  | "agent"
  | "budget"
  | "tool"
  | "policy"
  | "approval"
  | "retry"
  | "recovery"
  | "reconciliation"
  | "checkpoint"
  | "other";

export const EVENT_CATEGORY_LABELS: Record<EventCategory, string> = {
  run: "Run lifecycle",
  step: "Step lifecycle",
  model: "Model operations",
  agent: "Agent loop",
  budget: "Budget",
  tool: "Tool operations",
  policy: "Policy evaluation",
  approval: "Approvals",
  retry: "Retry & timeout",
  recovery: "Recovery",
  reconciliation: "Reconciliation",
  checkpoint: "Checkpoint",
  other: "Other",
};

export function getEventCategory(eventType: string): EventCategory {
  if (eventType.startsWith("run.")) return "run";
  if (eventType.startsWith("step.")) return "step";
  if (eventType.startsWith("model.")) return "model";
  if (eventType.startsWith("agent.")) return "agent";
  if (eventType.startsWith("budget.")) return "budget";
  if (eventType.startsWith("tool.")) return "tool";
  if (eventType.startsWith("policy.")) return "policy";
  if (eventType.startsWith("approval.")) return "approval";
  if (
    eventType.startsWith("retry.") ||
    eventType === "attempt.timeout" ||
    eventType === "deadline.exceeded"
  ) {
    return "retry";
  }
  if (eventType.startsWith("recovery.")) {
    if (eventType === "recovery.reconciliation_completed") return "reconciliation";
    return "recovery";
  }
  if (eventType.startsWith("reconciliation.") || eventType === "idempotency.conflict") {
    return "reconciliation";
  }
  if (eventType.startsWith("checkpoint.")) return "checkpoint";
  return "other";
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) {
    return "—";
  }
  if (ms < 1) {
    return `${(ms * 1000).toFixed(0)} µs`;
  }
  if (ms < 1000) {
    return `${ms.toFixed(ms < 10 ? 2 : 1)} ms`;
  }
  const s = ms / 1000;
  if (s < 60) {
    return `${s.toFixed(s < 10 ? 2 : 1)} s`;
  }
  const mins = Math.floor(s / 60);
  const rem = Math.floor(s % 60);
  return `${mins}m ${rem}s`;
}
