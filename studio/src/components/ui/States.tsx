import type { ReactNode } from "react";
import { AlertCircle, ChevronLeft, ChevronRight, Info, Inbox } from "lucide-react";
import { Button } from "./Button";

export function Notice({
  tone = "info",
  title,
  children,
}: {
  tone?: "info" | "success" | "warning" | "danger";
  title?: string;
  children: ReactNode;
}) {
  const styles =
    tone === "danger"
      ? "bg-[var(--status-danger-bg)] border-[var(--status-danger-border)] text-[var(--status-danger-fg)]"
      : tone === "warning"
        ? "bg-[var(--status-warning-bg)] border-[var(--status-warning-border)] text-[var(--status-warning-fg)]"
        : tone === "success"
          ? "bg-[var(--status-success-bg)] border-[var(--status-success-border)] text-[var(--status-success-fg)]"
          : "bg-[var(--accent-soft)] border-[var(--accent-border)] text-[var(--text-primary)]";

  const Icon = tone === "info" ? Info : AlertCircle;

  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={`flex items-start gap-2.5 rounded-[var(--radius-md)] border px-3.5 py-2.5 text-sm ${styles}`}
    >
      <Icon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <div className="min-w-0 space-y-0.5">
        {title ? <p className="font-medium">{title}</p> : null}
        <div className="text-xs leading-5 opacity-95">{children}</div>
      </div>
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
  icon,
}: {
  title: string;
  description: string;
  action?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-[var(--radius-lg)] border border-dashed border-[var(--border-strong)] bg-[var(--bg-surface)] px-6 py-12 text-center">
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-[var(--bg-surface-muted)] text-[var(--text-muted)]">
        {icon ?? <Inbox className="h-5 w-5" aria-hidden="true" />}
      </div>
      <h3 className="text-sm font-semibold text-[var(--text-primary)]">{title}</h3>
      <p className="mt-1 max-w-md text-sm text-[var(--text-secondary)]">{description}</p>
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function ErrorState({
  title,
  message,
  code,
  requestId,
  onRetry,
}: {
  title: string;
  message: string;
  code?: string;
  requestId?: string | null;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="rounded-[var(--radius-lg)] border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] p-5 text-[var(--status-danger-fg)]"
    >
      <div className="flex items-start gap-3">
        <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
        <div className="min-w-0 flex-1 space-y-1.5">
          <h3 className="text-sm font-semibold">{title}</h3>
          <p className="text-sm opacity-95">{message}</p>
          {code || requestId ? (
            <p className="font-mono text-xs opacity-80">
              {code ? `Code: ${code}` : null}
              {code && requestId ? " · " : null}
              {requestId ? `Request ID: ${requestId}` : null}
            </p>
          ) : null}
          {onRetry ? (
            <div className="pt-2">
              <Button size="sm" variant="secondary" onClick={onRetry}>
                Retry
              </Button>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

export function LoadingSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <div
      aria-busy="true"
      aria-label="Loading content"
      className="space-y-2.5 rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
    >
      {Array.from({ length: rows }).map((_, i) => (
        <div
          key={i}
          className="h-8 animate-pulse rounded-[var(--radius-sm)] bg-[var(--bg-surface-muted)]"
        />
      ))}
    </div>
  );
}

export function Pagination({
  offset,
  limit,
  itemCount,
  totalCount = null,
  onChangeOffset,
  disabled = false,
}: {
  offset: number;
  limit: number;
  itemCount: number;
  totalCount?: number | null;
  onChangeOffset: (nextOffset: number) => void;
  disabled?: boolean;
}) {
  const hasPrev = offset > 0;
  const hasNext = totalCount !== null ? offset + itemCount < totalCount : itemCount >= limit;
  const start = itemCount === 0 ? 0 : offset + 1;
  const end = offset + itemCount;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-3 text-xs text-[var(--text-secondary)]">
      <span>
        Showing{" "}
        <span className="font-medium text-[var(--text-primary)]">
          {start}–{end}
        </span>{" "}
        {totalCount !== null ? (
          <span>
            of <span className="font-medium text-[var(--text-primary)]">{totalCount}</span>
          </span>
        ) : (
          <span className="text-[var(--text-muted)]">(API omits global total count)</span>
        )}
      </span>
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant="secondary"
          disabled={disabled || !hasPrev}
          onClick={() => onChangeOffset(Math.max(0, offset - limit))}
        >
          <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Previous
        </Button>
        <Button
          size="sm"
          variant="secondary"
          disabled={disabled || !hasNext}
          onClick={() => onChangeOffset(offset + limit)}
        >
          Next
          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
        </Button>
      </div>
    </div>
  );
}
