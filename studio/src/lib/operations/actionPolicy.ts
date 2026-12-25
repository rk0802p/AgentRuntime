/**
 * Centralized, presentation-only action availability helpers derived from
 * AgentRuntime's RunStatus and ApprovalStatus enums.
 *
 * IMPORTANT: These checks are for UX only. The backend remains the sole
 * authority for authorization, approval binding, and state transitions.
 */

const TERMINAL_RUN_STATUSES = new Set(["succeeded", "failed", "cancelled"]);
const RESUMABLE_RUN_STATUSES = new Set(["pending", "running", "waiting_retry", "waiting_approval"]);
const CANCELLABLE_RUN_STATUSES = new Set([
  "pending",
  "running",
  "waiting_retry",
  "waiting_approval",
  "waiting_reconciliation",
  "cancelling",
]);

export interface RunActionAvailability {
  canResume: boolean;
  resumeLabel: string;
  resumeDisabledReason: string | null;
  canCancel: boolean;
  cancelDisabledReason: string | null;
  canReplay: boolean;
  isUnknownStatus: boolean;
  isReconciliationBlocked: boolean;
}

export function getRunActionAvailability(
  status: string,
  hasCapability: (cap: string) => boolean,
): RunActionAvailability {
  const isKnown =
    TERMINAL_RUN_STATUSES.has(status) ||
    RESUMABLE_RUN_STATUSES.has(status) ||
    CANCELLABLE_RUN_STATUSES.has(status);

  if (!isKnown) {
    // Unknown future statuses fail safely by withholding mutation controls.
    return {
      canResume: false,
      resumeLabel: "Resume",
      resumeDisabledReason: `Unrecognized run status '${status}'; mutations are withheld.`,
      canCancel: false,
      cancelDisabledReason: `Unrecognized run status '${status}'; mutations are withheld.`,
      canReplay: true,
      isUnknownStatus: true,
      isReconciliationBlocked: false,
    };
  }

  const isReconciliationBlocked = status === "waiting_reconciliation";
  const hasExecutor = hasCapability("resume_run");
  const hasCancel = hasCapability("cancel_run");

  let resumeLabel = "Resume";
  if (status === "pending") resumeLabel = "Start Run";
  if (status === "waiting_approval") resumeLabel = "Resume (after approval)";
  if (status === "waiting_retry") resumeLabel = "Resume Retry";

  let resumeDisabledReason: string | null = null;
  if (!hasExecutor) {
    resumeDisabledReason = "Requires executor or operator role.";
  } else if (isReconciliationBlocked) {
    resumeDisabledReason =
      "Blocked by waiting_reconciliation. Ambiguous external effects cannot be blindly retried.";
  } else if (TERMINAL_RUN_STATUSES.has(status)) {
    resumeDisabledReason = `Run is already in terminal status '${status}'.`;
  } else if (status === "cancelling") {
    resumeDisabledReason = "Run is currently cancelling.";
  } else if (!RESUMABLE_RUN_STATUSES.has(status)) {
    resumeDisabledReason = `Cannot resume from status '${status}'.`;
  }

  let cancelDisabledReason: string | null = null;
  if (!hasCancel) {
    cancelDisabledReason = "Requires executor or operator role.";
  } else if (TERMINAL_RUN_STATUSES.has(status)) {
    cancelDisabledReason = `Run is already in terminal status '${status}'.`;
  } else if (status === "cancelling") {
    cancelDisabledReason = "Cancellation has already been requested.";
  }

  return {
    canResume: resumeDisabledReason === null,
    resumeLabel,
    resumeDisabledReason,
    canCancel: cancelDisabledReason === null,
    cancelDisabledReason,
    canReplay: true,
    isUnknownStatus: false,
    isReconciliationBlocked,
  };
}

export function getApprovalActionAvailability(
  status: string,
  hasCapability: (cap: string) => boolean,
): { canDecide: boolean; disabledReason: string | null } {
  if (!hasCapability("decide_approval")) {
    return { canDecide: false, disabledReason: "Requires operator role." };
  }
  if (status !== "requested") {
    return {
      canDecide: false,
      disabledReason: `Approval is already in status '${status}' and cannot be changed.`,
    };
  }
  return { canDecide: true, disabledReason: null };
}

export interface ApprovalStatusMeta {
  label: string;
  tone: "neutral" | "info" | "success" | "warning" | "danger" | "reconcile";
}

export function getApprovalStatusMeta(status: string): ApprovalStatusMeta {
  switch (status) {
    case "requested":
      return { label: "Pending Review", tone: "warning" };
    case "approved":
      return { label: "Approved", tone: "success" };
    case "rejected":
      return { label: "Rejected", tone: "danger" };
    case "expired":
      return { label: "Expired", tone: "neutral" };
    case "cancelled":
      return { label: "Cancelled", tone: "neutral" };
    default:
      return { label: `Unknown (${status})`, tone: "reconcile" };
  }
}

export interface ReplayStatusMeta {
  label: string;
  tone: "neutral" | "info" | "success" | "warning" | "danger" | "reconcile";
}

export function getReplayStatusMeta(status: string): ReplayStatusMeta {
  switch (status) {
    case "verified":
      return { label: "Verified", tone: "success" };
    case "incomplete":
      return { label: "Incomplete", tone: "warning" };
    case "inconsistent":
      return { label: "Inconsistent", tone: "danger" };
    case "unsupported_record_version":
      return { label: "Unsupported Version", tone: "reconcile" };
    case "replay_unavailable":
      return { label: "Unavailable", tone: "neutral" };
    default:
      return { label: `Unknown (${status})`, tone: "reconcile" };
  }
}

/**
 * Generate a deterministic-format client-side operation idempotency key.
 * This is only a client handle; the backend SQLite idempotency ledger
 * provides the authoritative durability guarantee.
 */
export function generateIdempotencyKey(prefix = "studio"): string {
  const rand =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  return `${prefix}-${rand}`;
}
