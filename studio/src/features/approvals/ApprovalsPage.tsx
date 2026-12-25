import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { CheckCircle2, Clock, RefreshCw, ShieldAlert, XCircle } from "lucide-react";
import { RequireSession } from "@/features/auth/RequireSession";
import { useAuth } from "@/features/auth/AuthContext";
import {
  useApprovalDetailQuery,
  useApprovalsQuery,
  useDecideApprovalMutation,
} from "@/lib/query/hooks";
import { isAmbiguousMutationError, StudioApiError } from "@/lib/api/errors";
import {
  getApprovalActionAvailability,
  getApprovalStatusMeta,
} from "@/lib/operations/actionPolicy";
import { formatTimestamp } from "@/lib/formatting/format";
import { Button } from "@/components/ui/Button";
import { CodeId } from "@/components/ui/CodeId";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { SafeJsonInspector } from "@/components/ui/SafeJsonInspector";
import { EmptyState, ErrorState, LoadingSkeleton, Notice } from "@/components/ui/States";
import { StatusBadge } from "@/components/ui/StatusBadge";

const STATUS_OPTIONS = [
  { value: "requested", label: "Pending" },
  { value: "all", label: "All statuses" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "expired", label: "Expired" },
  { value: "cancelled", label: "Cancelled" },
] as const;

interface FeedbackBanner {
  tone: "success" | "warning" | "danger" | "info";
  title: string;
  message: string;
}

function ApprovalsContent() {
  const { hasCapability, identity } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const [statusFilter, setStatusFilter] = useState<string>(
    searchParams.get("status") ?? "requested",
  );
  const runFilter = searchParams.get("run_id") ?? "";
  const selectedId = searchParams.get("approval");

  const [pendingDecision, setPendingDecision] = useState<"approve" | "reject" | null>(null);
  const [decisionNote, setDecisionNote] = useState("");
  const [feedback, setFeedback] = useState<FeedbackBanner | null>(null);

  const listQuery = useApprovalsQuery({
    status: statusFilter,
    runId: runFilter || null,
    limit: 100,
    offset: 0,
  });

  const detailQuery = useApprovalDetailQuery(selectedId);
  const decideMutation = useDecideApprovalMutation();

  const approvals = useMemo(() => listQuery.data ?? [], [listQuery.data]);
  const selectedApproval = useMemo(() => {
    if (detailQuery.data && detailQuery.data.approval_id === selectedId) {
      return detailQuery.data;
    }
    return approvals.find((a) => a.approval_id === selectedId) ?? approvals[0] ?? null;
  }, [approvals, detailQuery.data, selectedId]);

  const availability = selectedApproval
    ? getApprovalActionAvailability(selectedApproval.status, hasCapability)
    : null;

  function selectApproval(approvalId: string) {
    setFeedback(null);
    setPendingDecision(null);
    setDecisionNote("");
    const next = new URLSearchParams(searchParams);
    next.set("approval", approvalId);
    setSearchParams(next, { replace: true });
  }

  function handleStatusFilterChange(nextStatus: string) {
    setStatusFilter(nextStatus);
    const next = new URLSearchParams(searchParams);
    next.set("status", nextStatus);
    next.delete("approval");
    setSearchParams(next, { replace: true });
  }

  async function confirmDecision() {
    if (!selectedApproval || !pendingDecision || decideMutation.isPending) return;
    setFeedback(null);
    try {
      const res = await decideMutation.mutateAsync({
        approvalId: selectedApproval.approval_id,
        runId: selectedApproval.run_id,
        body: {
          decision: pendingDecision,
          note: decisionNote.trim() || null,
        },
      });
      setPendingDecision(null);
      setDecisionNote("");
      setFeedback({
        tone: res.result.status === "approved" ? "success" : "info",
        title: `Decision recorded: ${res.result.status}`,
        message:
          res.result.status === "approved"
            ? "Approval persisted by the backend. Approving authorizes the exact bound operation; open the run to explicitly resume execution."
            : "Rejection persisted by the backend. The protected operation will not execute under this request.",
      });
    } catch (err) {
      setPendingDecision(null);
      if (isAmbiguousMutationError(err)) {
        setFeedback({
          tone: "warning",
          title: "Decision outcome unknown",
          message:
            "The network request failed or timed out before confirmation. Refreshing authoritative approval state before offering another decision — do not retry blindly.",
        });
        void detailQuery.refetch();
        void listQuery.refetch();
      } else if (err instanceof StudioApiError && err.kind === "conflict") {
        setFeedback({
          tone: "warning",
          title: "Approval state conflict",
          message: `${err.message} (${err.code}). Refreshing the latest persisted approval record.`,
        });
        void detailQuery.refetch();
        void listQuery.refetch();
      } else if (err instanceof StudioApiError && err.kind === "forbidden") {
        setFeedback({
          tone: "danger",
          title: "Permission denied (403)",
          message: err.message,
        });
      } else {
        setFeedback({
          tone: "danger",
          title: "Unable to record decision",
          message: err instanceof StudioApiError ? err.message : "Unexpected error.",
        });
      }
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <p className="text-sm text-[var(--text-secondary)]">
            Persistent human-in-the-loop approval requests stored in SQLite. Decisions are bound to
            exact argument hashes and policy versions, and actor identity is always derived
            server-side.
          </p>
          {identity ? (
            <p className="text-xs text-[var(--text-muted)]">
              Signed in as{" "}
              <code className="font-mono text-[var(--text-primary)]">{identity.actor_id}</code>{" "}
              (role: <code className="font-mono text-[var(--text-primary)]">{identity.role}</code>).
              {!hasCapability("decide_approval")
                ? " Read-only view — operator role required to approve or reject."
                : ""}
            </p>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor="approval-status-filter">
            Filter approvals by status
          </label>
          <select
            id="approval-status-filter"
            value={statusFilter}
            onChange={(e) => handleStatusFilterChange(e.target.value)}
            className="h-8 rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 text-xs text-[var(--text-primary)]"
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => {
              void listQuery.refetch();
              if (selectedApproval) void detailQuery.refetch();
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Refresh
          </Button>
        </div>
      </div>

      {runFilter ? (
        <Notice tone="info" title="Filtered by run">
          Showing approvals for run <CodeId value={runFilter} label="run ID" />.{" "}
          <button
            type="button"
            className="underline"
            onClick={() => {
              const next = new URLSearchParams(searchParams);
              next.delete("run_id");
              setSearchParams(next, { replace: true });
            }}
          >
            Clear filter
          </button>
        </Notice>
      ) : null}

      {feedback ? (
        <Notice tone={feedback.tone} title={feedback.title}>
          {feedback.message}
        </Notice>
      ) : null}

      {listQuery.isLoading ? (
        <LoadingSkeleton rows={6} />
      ) : listQuery.isError ? (
        <ErrorState
          title="Unable to load approvals"
          message={
            listQuery.error instanceof StudioApiError
              ? listQuery.error.message
              : "Approval listing request failed."
          }
          code={listQuery.error instanceof StudioApiError ? listQuery.error.code : undefined}
          requestId={
            listQuery.error instanceof StudioApiError ? listQuery.error.requestId : undefined
          }
          onRetry={() => void listQuery.refetch()}
        />
      ) : approvals.length === 0 ? (
        <EmptyState
          title={
            statusFilter === "requested"
              ? "No pending approval requests"
              : "No approvals match this filter"
          }
          description="When a workflow hits a REQUIRE_APPROVAL policy rule, the runtime pauses and persists the request here."
        />
      ) : (
        <div className="grid gap-5 lg:grid-cols-[minmax(0,360px)_minmax(0,1fr)]">
          {/* Request list */}
          <div className="space-y-2">
            <div className="text-xs text-[var(--text-muted)]">
              Showing {approvals.length} record{approvals.length === 1 ? "" : "s"} (loaded page)
            </div>
            <ul className="space-y-2" aria-label="Approval requests">
              {approvals.map((item) => {
                const meta = getApprovalStatusMeta(item.status);
                const isSelected = selectedApproval?.approval_id === item.approval_id;
                return (
                  <li key={item.approval_id}>
                    <button
                      type="button"
                      onClick={() => selectApproval(item.approval_id)}
                      className={`w-full rounded-[var(--radius-md)] border p-3 text-left transition-colors ${
                        isSelected
                          ? "border-[var(--accent)] bg-[var(--accent-soft)]/50"
                          : "border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <span className="font-mono text-xs font-semibold text-[var(--text-primary)]">
                          {item.tool_name}
                        </span>
                        <StatusBadge label={meta.label} tone={meta.tone} />
                      </div>
                      <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-secondary)]">
                        <span className="font-mono">
                          {item.step_id ?? item.step_run_id.slice(0, 10)}
                        </span>
                        <span>·</span>
                        <span className="font-mono">{item.run_id.slice(0, 12)}</span>
                      </div>
                      <div className="mt-1 flex items-center gap-1 text-[11px] text-[var(--text-muted)]">
                        <Clock className="h-3 w-3 shrink-0" aria-hidden="true" />
                        <span>Expires {formatTimestamp(item.expires_at)}</span>
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>

          {/* Review & decision panel */}
          {selectedApproval ? (
            <section
              aria-label="Approval review panel"
              className="space-y-4 rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5"
            >
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-4">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <ShieldAlert className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                    <h2 className="font-mono text-base font-semibold text-[var(--text-primary)]">
                      {selectedApproval.tool_name}
                    </h2>
                    <span className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-secondary)]">
                      v{selectedApproval.tool_version}
                    </span>
                  </div>
                  <p className="text-xs text-[var(--text-secondary)]">{selectedApproval.reason}</p>
                </div>
                <StatusBadge
                  label={getApprovalStatusMeta(selectedApproval.status).label}
                  tone={getApprovalStatusMeta(selectedApproval.status).tone}
                />
              </div>

              <dl className="grid gap-3 text-xs sm:grid-cols-2">
                <div>
                  <dt className="text-[var(--text-muted)]">Approval ID</dt>
                  <dd className="mt-0.5">
                    <CodeId value={selectedApproval.approval_id} label="approval ID" />
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Run &amp; Step</dt>
                  <dd className="mt-0.5 flex flex-wrap items-center gap-2">
                    <Link
                      to={`/runs/${encodeURIComponent(selectedApproval.run_id)}${
                        selectedApproval.step_id
                          ? `?step=${encodeURIComponent(selectedApproval.step_id)}`
                          : ""
                      }`}
                      className="font-mono text-[var(--accent)] hover:underline"
                    >
                      {selectedApproval.run_id.slice(0, 14)}…
                    </Link>
                    {selectedApproval.step_id ? (
                      <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[11px]">
                        {selectedApproval.step_id}
                      </span>
                    ) : null}
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Policy Binding</dt>
                  <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                    {selectedApproval.policy_id} v{selectedApproval.policy_version}
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Argument Hash (immutable)</dt>
                  <dd className="mt-0.5">
                    <CodeId
                      value={selectedApproval.argument_hash}
                      head={10}
                      tail={8}
                      label="argument hash"
                    />
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Logical Operation ID</dt>
                  <dd className="mt-0.5">
                    <CodeId
                      value={selectedApproval.logical_operation_id}
                      head={10}
                      tail={6}
                      label="logical operation ID"
                    />
                  </dd>
                </div>
                <div>
                  <dt className="text-[var(--text-muted)]">Expiration</dt>
                  <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                    {formatTimestamp(selectedApproval.expires_at)}
                  </dd>
                </div>
                {selectedApproval.requested_at ? (
                  <div>
                    <dt className="text-[var(--text-muted)]">Requested At</dt>
                    <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                      {formatTimestamp(selectedApproval.requested_at)}
                    </dd>
                  </div>
                ) : null}
                {selectedApproval.decided_by ? (
                  <div>
                    <dt className="text-[var(--text-muted)]">Decided By (server-derived)</dt>
                    <dd className="mt-0.5 font-mono text-[var(--text-primary)]">
                      {selectedApproval.decided_by}
                      {selectedApproval.decided_at
                        ? ` · ${formatTimestamp(selectedApproval.decided_at)}`
                        : ""}
                    </dd>
                  </div>
                ) : null}
              </dl>

              {selectedApproval.decision_note ? (
                <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-3 py-2 text-xs">
                  <span className="font-medium text-[var(--text-secondary)]">Decision note: </span>
                  <span className="text-[var(--text-primary)]">
                    {selectedApproval.decision_note}
                  </span>
                </div>
              ) : null}

              <div className="space-y-1.5">
                <h3 className="text-xs font-semibold text-[var(--text-primary)]">
                  Redacted Operation Summary (read-only)
                </h3>
                <SafeJsonInspector
                  value={selectedApproval.arguments_redacted}
                  label="approval summary"
                  defaultOpenDepth={2}
                />
                <p className="text-[11px] text-[var(--text-muted)]">
                  Arguments cannot be edited during review. The backend enforces exact argument-hash
                  and policy-version binding before allowing execution.
                </p>
              </div>

              <div className="space-y-2 border-t border-[var(--border-subtle)] pt-4">
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={!availability?.canDecide || decideMutation.isPending}
                    onClick={() => setPendingDecision("approve")}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                    Approve Request
                  </Button>
                  <Button
                    size="sm"
                    variant="danger"
                    disabled={!availability?.canDecide || decideMutation.isPending}
                    onClick={() => setPendingDecision("reject")}
                  >
                    <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                    Reject Request
                  </Button>
                  <Link
                    to={`/runs/${encodeURIComponent(selectedApproval.run_id)}`}
                    className="ml-auto text-xs font-medium text-[var(--accent)] hover:underline"
                  >
                    Open Run Inspector
                  </Link>
                </div>
                {availability?.disabledReason ? (
                  <p className="text-[11px] text-[var(--text-muted)]">
                    {availability.disabledReason}
                  </p>
                ) : null}
              </div>
            </section>
          ) : null}
        </div>
      )}

      <ConfirmDialog
        open={pendingDecision !== null}
        title={
          pendingDecision === "approve" ? "Confirm Approval Decision" : "Confirm Rejection Decision"
        }
        description={
          pendingDecision === "approve"
            ? "Approving persists your decision bound to this exact argument hash and policy version. It does not automatically execute the run — you will still need to resume execution."
            : "Rejecting permanently denies this pending approval request and prevents the bound operation from executing."
        }
        confirmLabel={pendingDecision === "approve" ? "Approve" : "Reject"}
        variant={pendingDecision === "reject" ? "danger" : "primary"}
        isPending={decideMutation.isPending}
        onConfirm={() => void confirmDecision()}
        onCancel={() => setPendingDecision(null)}
      >
        <div>
          <label
            htmlFor="approval-decision-note"
            className="block text-xs font-medium text-[var(--text-secondary)]"
          >
            Decision note (optional)
          </label>
          <textarea
            id="approval-decision-note"
            rows={3}
            maxLength={512}
            value={decisionNote}
            onChange={(e) => setDecisionNote(e.target.value)}
            placeholder="Record brief context for the audit trail…"
            className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] px-2.5 py-2 text-xs text-[var(--text-primary)]"
          />
        </div>
        <p className="text-[11px] text-[var(--text-muted)]">
          Actor identity is derived strictly from your authenticated bearer token on the server.
        </p>
      </ConfirmDialog>
    </div>
  );
}

export function ApprovalsPage() {
  return (
    <RequireSession>
      <ApprovalsContent />
    </RequireSession>
  );
}
