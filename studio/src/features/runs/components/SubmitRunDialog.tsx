import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Play, Send, X } from "lucide-react";
import { useSubmitRunMutation } from "@/lib/query/hooks";
import { isAmbiguousMutationError, StudioApiError } from "@/lib/api/errors";
import { generateIdempotencyKey } from "@/lib/operations/actionPolicy";
import { Button } from "@/components/ui/Button";
import { CodeId } from "@/components/ui/CodeId";
import { Notice } from "@/components/ui/States";
import type { WorkflowDetailResponse, WorkflowSummary } from "@/types/api";

export interface SubmitRunDialogProps {
  open: boolean;
  workflow: WorkflowSummary | WorkflowDetailResponse;
  onClose: () => void;
}

const MAX_INPUT_BYTES = 128 * 1024;

function parseInputsObject(
  raw: string,
): { ok: true; value: Record<string, unknown> } | { ok: false; error: string } {
  if (new Blob([raw]).size > MAX_INPUT_BYTES) {
    return { ok: false, error: `Inputs exceed the ${MAX_INPUT_BYTES / 1024} KB limit.` };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: true, value: {} };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? `Invalid JSON: ${err.message}` : "Invalid JSON syntax.",
    };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { ok: false, error: 'Inputs must be a JSON object (e.g. {"x": 42}).' };
  }
  return { ok: true, value: parsed as Record<string, unknown> };
}

/**
 * Version-pinned durable run submission dialog.
 *
 * - Always pins to the selected workflow_version_id (never latest name).
 * - Defaults to safe submit-only (HTTP 202 Accepted -> pending).
 * - Keeps inputs strictly in React memory (never persisted to browser storage).
 * - Preserves a stable idempotency_key across retries of an unchanged logical
 *   submission and regenerates it when the user changes inputs or mode.
 */
export function SubmitRunDialog({ open, workflow, onClose }: SubmitRunDialogProps) {
  const navigate = useNavigate();
  const submitMutation = useSubmitRunMutation();
  const cancelBtnRef = useRef<HTMLButtonElement | null>(null);

  const [inputsText, setInputsText] = useState("{}");
  const [executeNow, setExecuteNow] = useState(false);
  const [idempotencyKey, setIdempotencyKey] = useState(() => generateIdempotencyKey("studio-run"));
  const [validationError, setValidationError] = useState<string | null>(null);
  const [resultFeedback, setResultFeedback] = useState<{
    tone: "success" | "warning" | "danger" | "info";
    title: string;
    message: string;
    runId?: string;
  } | null>(null);

  useEffect(() => {
    if (!open) return;
    cancelBtnRef.current?.focus();
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitMutation.isPending) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, open, submitMutation.isPending]);

  if (!open) return null;

  function handleInputsChange(next: string) {
    setInputsText(next);
    setValidationError(null);
    setResultFeedback(null);
    // Changing the logical payload generates a fresh idempotency key so
    // we never reuse a key with conflicting inputs.
    setIdempotencyKey(generateIdempotencyKey("studio-run"));
  }

  function handleExecuteNowChange(next: boolean) {
    setExecuteNow(next);
    setResultFeedback(null);
  }

  async function handleSubmit() {
    if (submitMutation.isPending) return;
    setValidationError(null);
    setResultFeedback(null);

    const parsed = parseInputsObject(inputsText);
    if (!parsed.ok) {
      setValidationError(parsed.error);
      return;
    }

    try {
      const { result } = await submitMutation.mutateAsync({
        workflow_version_id: workflow.workflow_version_id,
        inputs: parsed.value,
        idempotency_key: idempotencyKey,
        execute_now: executeNow,
      });
      setResultFeedback({
        tone: result.deduplicated ? "info" : "success",
        title: result.deduplicated
          ? "Duplicate submission deduplicated"
          : executeNow
            ? `Run executed (${result.status})`
            : `Run accepted (${result.status})`,
        message: result.deduplicated
          ? `Idempotency key matched an existing durable run (${result.run_id}). No duplicate run was created.`
          : executeNow
            ? `The backend executed the workflow synchronously and returned status '${result.status}'.`
            : "The run has been durably persisted as pending (HTTP 202 Accepted). It has not started executing yet — open the Run Inspector to start it explicitly.",
        runId: result.run_id,
      });
    } catch (err) {
      if (isAmbiguousMutationError(err)) {
        setResultFeedback({
          tone: "warning",
          title: "Submission outcome unknown",
          message:
            "The network response was lost or timed out. Your idempotency key has been preserved so retrying this exact unchanged submission is safe against creating a duplicate run.",
        });
      } else if (err instanceof StudioApiError && err.kind === "conflict") {
        setResultFeedback({
          tone: "warning",
          title: "Idempotency or state conflict (409)",
          message: `${err.message} (${err.code}).`,
        });
      } else if (err instanceof StudioApiError && err.kind === "forbidden") {
        setResultFeedback({
          tone: "danger",
          title: "Permission denied (403)",
          message: err.message,
        });
      } else {
        setResultFeedback({
          tone: "danger",
          title: "Submission rejected",
          message: err instanceof StudioApiError ? err.message : "Unable to submit run.",
        });
      }
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 p-4"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !submitMutation.isPending) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="submit-run-title"
        className="w-full max-w-xl rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-xl"
      >
        <div className="flex items-start justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
          <div>
            <h2
              id="submit-run-title"
              className="text-base font-semibold text-[var(--text-primary)]"
            >
              Submit Workflow Run
            </h2>
            <p className="mt-0.5 text-xs text-[var(--text-secondary)]">
              Pinned strictly to <span className="font-mono font-medium">{workflow.name}</span>{" "}
              <span className="font-mono">v{workflow.version}</span>.
            </p>
          </div>
          <button
            type="button"
            disabled={submitMutation.isPending}
            onClick={onClose}
            aria-label="Close submit run dialog"
            className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-sm)] text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="mt-4 space-y-3.5 text-xs">
          <div className="grid gap-2 rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-3 sm:grid-cols-2">
            <div>
              <div className="text-[var(--text-muted)]">Workflow Version ID</div>
              <CodeId value={workflow.workflow_version_id} head={10} tail={6} label="version ID" />
            </div>
            <div>
              <div className="text-[var(--text-muted)]">Definition Hash</div>
              <CodeId value={workflow.definition_hash} head={10} tail={6} label="definition hash" />
            </div>
            <div className="sm:col-span-2">
              <div className="text-[var(--text-muted)]">Logical Submission Idempotency Key</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-2">
                <CodeId value={idempotencyKey} head={16} tail={8} label="idempotency key" />
                <button
                  type="button"
                  disabled={submitMutation.isPending}
                  onClick={() => {
                    setIdempotencyKey(generateIdempotencyKey("studio-run"));
                    setResultFeedback(null);
                  }}
                  className="text-[11px] font-medium text-[var(--accent)] hover:underline"
                >
                  New key
                </button>
              </div>
            </div>
          </div>

          <div>
            <label
              htmlFor="submit-run-inputs"
              className="block font-medium text-[var(--text-secondary)]"
            >
              Runtime Inputs (JSON object, kept in memory only)
            </label>
            <textarea
              id="submit-run-inputs"
              rows={5}
              value={inputsText}
              onChange={(e) => handleInputsChange(e.target.value)}
              spellCheck={false}
              className="mt-1 w-full rounded-[var(--radius-sm)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5 font-mono text-xs text-[var(--text-primary)]"
            />
            {validationError ? (
              <p role="alert" className="mt-1 text-xs text-[var(--status-danger-fg)]">
                {validationError}
              </p>
            ) : null}
          </div>

          <label className="flex items-start gap-2 rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)] p-2.5">
            <input
              type="checkbox"
              checked={executeNow}
              onChange={(e) => handleExecuteNowChange(e.target.checked)}
              className="mt-0.5"
            />
            <span>
              <span className="font-medium text-[var(--text-primary)]">Execute immediately</span>{" "}
              <span className="text-[var(--text-muted)]">
                (off by default — when unchecked, backend persists a pending run and returns{" "}
                <code className="font-mono">202 Accepted</code> without executing)
              </span>
            </span>
          </label>

          {resultFeedback ? (
            <Notice tone={resultFeedback.tone} title={resultFeedback.title}>
              <p>{resultFeedback.message}</p>
              {resultFeedback.runId ? (
                <div className="mt-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      const targetId = resultFeedback.runId;
                      if (!targetId) return;
                      onClose();
                      void navigate(`/runs/${encodeURIComponent(targetId)}`);
                    }}
                  >
                    Open Run Inspector
                  </Button>
                </div>
              ) : null}
            </Notice>
          ) : null}
        </div>

        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <Button
            ref={cancelBtnRef}
            size="sm"
            variant="secondary"
            disabled={submitMutation.isPending}
            onClick={onClose}
          >
            Close
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={submitMutation.isPending}
            onClick={() => void handleSubmit()}
          >
            {executeNow ? (
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <Send className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {submitMutation.isPending
              ? "Submitting…"
              : executeNow
                ? "Submit & Execute"
                : "Submit Run (202)"}
          </Button>
        </div>
      </div>
    </div>
  );
}
