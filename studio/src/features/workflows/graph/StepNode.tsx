import { Handle, Position, type NodeProps } from "@xyflow/react";
import { Bot, Code2, HelpCircle, RotateCw, ShieldAlert, Wrench } from "lucide-react";
import { getStepStatusMeta, type StatusTone } from "@/lib/formatting/format";
import { getStepHandlerLabel, type WorkflowNodeData } from "./workflowGraph";

const BORDER_BY_TONE: Record<StatusTone, string> = {
  success: "border-[var(--status-success-border)]",
  warning: "border-[var(--status-warning-border)]",
  danger: "border-[var(--status-danger-border)]",
  info: "border-[var(--status-info-border)]",
  reconcile: "border-[var(--status-reconcile-border)]",
  neutral: "border-[var(--border-strong)]",
};

const PILL_BY_TONE: Record<StatusTone, string> = {
  success: "bg-[var(--status-success-bg)] text-[var(--status-success-fg)]",
  warning: "bg-[var(--status-warning-bg)] text-[var(--status-warning-fg)]",
  danger: "bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)]",
  info: "bg-[var(--status-info-bg)] text-[var(--status-info-fg)]",
  reconcile: "bg-[var(--status-reconcile-bg)] text-[var(--status-reconcile-fg)]",
  neutral: "bg-[var(--status-neutral-bg)] text-[var(--status-neutral-fg)]",
};

function StepTypeIcon({ type }: { type: string }) {
  const cls = "h-3.5 w-3.5 shrink-0 text-[var(--text-secondary)]";
  switch (type) {
    case "function":
      return <Code2 className={cls} aria-hidden="true" />;
    case "tool":
      return <Wrench className={cls} aria-hidden="true" />;
    case "agent":
      return <Bot className={cls} aria-hidden="true" />;
    default:
      return <HelpCircle className={cls} aria-hidden="true" />;
  }
}

export function StepNode({ data }: NodeProps) {
  const nodeData = data as WorkflowNodeData;
  const { step, runtimeStep, hasRuntimeOverlay, isSelected, isHighlighted } = nodeData;
  const statusMeta = hasRuntimeOverlay ? getStepStatusMeta(runtimeStep?.status ?? "pending") : null;
  const borderClass = statusMeta
    ? BORDER_BY_TONE[statusMeta.tone]
    : "border-[var(--border-strong)]";
  const ringClass = isSelected
    ? "ring-2 ring-[var(--accent)] ring-offset-1"
    : isHighlighted
      ? "ring-2 ring-[var(--status-info-fg)] ring-offset-1"
      : "";
  const isSkipped = runtimeStep?.status === "skipped";

  return (
    <div
      className={`w-[248px] rounded-[var(--radius-md)] border bg-[var(--bg-surface)] px-3 py-2.5 text-left shadow-[var(--shadow-xs)] transition-shadow ${borderClass} ${ringClass} ${isSkipped ? "border-dashed opacity-85" : ""}`}
      data-testid={`dag-node-${step.id}`}
      data-step-status={runtimeStep?.status ?? "definition"}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]"
      />

      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-1.5">
          <StepTypeIcon type={step.type} />
          <span
            className="truncate font-mono text-xs font-semibold text-[var(--text-primary)]"
            title={step.id}
          >
            {step.id}
          </span>
        </div>
        <span className="shrink-0 rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wide text-[var(--text-secondary)]">
          {step.type}
        </span>
      </div>

      <p
        className="mt-1 truncate text-[11px] text-[var(--text-secondary)]"
        title={getStepHandlerLabel(step)}
      >
        {getStepHandlerLabel(step)}
      </p>

      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        {statusMeta ? (
          <span
            className={`inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-medium ${PILL_BY_TONE[statusMeta.tone]}`}
          >
            {statusMeta.label}
          </span>
        ) : (
          <span className="inline-flex items-center rounded-full bg-[var(--bg-surface-muted)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--text-muted)]">
            Definition
          </span>
        )}

        {runtimeStep && runtimeStep.attempt_count > 0 ? (
          <span className="font-mono text-[10px] text-[var(--text-secondary)]">
            {runtimeStep.attempt_count} {runtimeStep.attempt_count === 1 ? "att" : "atts"}
          </span>
        ) : null}

        {nodeData.hasRetryPolicy ? (
          <span
            className="inline-flex items-center gap-0.5 rounded bg-[var(--bg-surface-muted)] px-1 py-0.5 text-[10px] text-[var(--text-secondary)]"
            title={`Max attempts: ${step.retry_policy?.max_attempts ?? 1}`}
          >
            <RotateCw className="h-2.5 w-2.5" aria-hidden="true" />
            <span>{step.retry_policy?.max_attempts}x</span>
          </span>
        ) : null}

        {nodeData.requiresApproval ? (
          <span
            className="inline-flex items-center gap-0.5 rounded bg-[var(--status-warning-bg)] px-1 py-0.5 text-[10px] text-[var(--status-warning-fg)]"
            title="Approval required"
          >
            <ShieldAlert className="h-2.5 w-2.5" aria-hidden="true" />
            <span>Approval</span>
          </span>
        ) : null}

        {nodeData.isAllSettledJoin ? (
          <span
            className="inline-flex items-center rounded bg-[var(--status-info-bg)] px-1 py-0.5 font-mono text-[10px] text-[var(--status-info-fg)]"
            title="Fan-in join executes once all upstream branches settle with at least one success"
          >
            join:settled
          </span>
        ) : null}
      </div>

      <Handle
        type="source"
        position={Position.Right}
        className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]"
      />
    </div>
  );
}
