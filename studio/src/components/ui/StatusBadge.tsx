import {
  AlertCircle,
  CheckCircle2,
  Clock,
  HelpCircle,
  Loader2,
  MinusCircle,
  RefreshCw,
} from "lucide-react";
import type { StatusTone } from "@/lib/formatting/format";

interface StatusBadgeProps {
  label: string;
  tone: StatusTone;
  icon?: "auto" | "none";
}

const TONE_CLASSES: Record<StatusTone, string> = {
  success:
    "bg-[var(--status-success-bg)] text-[var(--status-success-fg)] border-[var(--status-success-border)]",
  warning:
    "bg-[var(--status-warning-bg)] text-[var(--status-warning-fg)] border-[var(--status-warning-border)]",
  danger:
    "bg-[var(--status-danger-bg)] text-[var(--status-danger-fg)] border-[var(--status-danger-border)]",
  info: "bg-[var(--status-info-bg)] text-[var(--status-info-fg)] border-[var(--status-info-border)]",
  reconcile:
    "bg-[var(--status-reconcile-bg)] text-[var(--status-reconcile-fg)] border-[var(--status-reconcile-border)]",
  neutral:
    "bg-[var(--status-neutral-bg)] text-[var(--status-neutral-fg)] border-[var(--status-neutral-border)]",
};

function ToneIcon({ tone }: { tone: StatusTone }) {
  const cls = "h-3.5 w-3.5 shrink-0";
  switch (tone) {
    case "success":
      return <CheckCircle2 className={cls} aria-hidden="true" />;
    case "danger":
      return <AlertCircle className={cls} aria-hidden="true" />;
    case "warning":
      return <Clock className={cls} aria-hidden="true" />;
    case "info":
      return <Loader2 className={`${cls} animate-spin`} aria-hidden="true" />;
    case "reconcile":
      return <RefreshCw className={cls} aria-hidden="true" />;
    case "neutral":
      return <MinusCircle className={cls} aria-hidden="true" />;
    default:
      return <HelpCircle className={cls} aria-hidden="true" />;
  }
}

/**
 * Semantic status pill pairing color with an icon and explicit text label
 * so status is never communicated by color alone.
 */
export function StatusBadge({ label, tone, icon = "auto" }: StatusBadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-medium ${TONE_CLASSES[tone]}`}
    >
      {icon === "auto" ? <ToneIcon tone={tone} /> : null}
      <span>{label}</span>
    </span>
  );
}
