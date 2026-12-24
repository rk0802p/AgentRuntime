import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Search } from "lucide-react";
import type { EventItemResponse, EventPageResponse } from "@/types/api";
import { EVENT_CATEGORY_LABELS, formatTimestamp, getEventCategory } from "@/lib/formatting/format";
import { CodeId } from "@/components/ui/CodeId";
import { Input, Select } from "@/components/ui/Inputs";
import { Button } from "@/components/ui/Button";
import { SafeJsonInspector } from "@/components/ui/SafeJsonInspector";
import { EmptyState, ErrorState, LoadingSkeleton } from "@/components/ui/States";
import { StudioApiError } from "@/lib/api/errors";

interface EventTimelinePanelProps {
  page: EventPageResponse | undefined;
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  stepFilter: string;
  eventTypePrefix: string;
  offset: number;
  limit: number;
  knownStepIds: string[];
  selectedStepId: string | null;
  onChangeStepFilter: (stepId: string) => void;
  onChangeEventTypePrefix: (prefix: string) => void;
  onChangeOffset: (nextOffset: number) => void;
  onSelectEvent: (ev: EventItemResponse) => void;
  onRetry: () => void;
}

const EVENT_PREFIX_OPTIONS = [
  { value: "", label: "All event categories" },
  { value: "run.", label: "Run lifecycle (run.*)" },
  { value: "step.", label: "Step lifecycle (step.*)" },
  { value: "model.", label: "Model operations (model.*)" },
  { value: "agent.", label: "Agent loop (agent.*)" },
  { value: "tool.", label: "Tool operations (tool.*)" },
  { value: "policy.", label: "Policy evaluation (policy.*)" },
  { value: "approval.", label: "Approvals (approval.*)" },
  { value: "retry.", label: "Retries (retry.*)" },
  { value: "recovery.", label: "Recovery (recovery.*)" },
  { value: "reconciliation.", label: "Reconciliation (reconciliation.*)" },
  { value: "checkpoint.", label: "Checkpoints (checkpoint.*)" },
];

export function EventTimelinePanel({
  page,
  isLoading,
  isError,
  error,
  stepFilter,
  eventTypePrefix,
  offset,
  limit,
  knownStepIds,
  selectedStepId,
  onChangeStepFilter,
  onChangeEventTypePrefix,
  onChangeOffset,
  onSelectEvent,
  onRetry,
}: EventTimelinePanelProps) {
  const [localSearch, setLocalSearch] = useState("");
  const [expandedEventId, setExpandedEventId] = useState<string | null>(null);

  // Deduplicate by event_id and keep authoritative monotonic sequence order.
  const orderedEvents = useMemo(() => {
    const raw = page?.events ?? [];
    const seen = new Set<string>();
    const deduped: EventItemResponse[] = [];
    for (const ev of raw) {
      if (seen.has(ev.event_id)) continue;
      seen.add(ev.event_id);
      deduped.push(ev);
    }
    deduped.sort((a, b) => a.sequence - b.sequence);
    return deduped;
  }, [page?.events]);

  const filteredEvents = useMemo(() => {
    const term = localSearch.trim().toLowerCase();
    if (!term) return orderedEvents;
    return orderedEvents.filter(
      (ev) =>
        ev.event_type.toLowerCase().includes(term) ||
        (ev.step_id?.toLowerCase().includes(term) ?? false) ||
        (ev.attempt_id?.toLowerCase().includes(term) ?? false) ||
        JSON.stringify(ev.payload).toLowerCase().includes(term),
    );
  }, [localSearch, orderedEvents]);

  const hasSequenceGap = useMemo(() => {
    if (stepFilter || eventTypePrefix) return false;
    for (let i = 1; i < orderedEvents.length; i += 1) {
      const prev = orderedEvents[i - 1];
      const curr = orderedEvents[i];
      if (prev && curr && curr.sequence - prev.sequence > 1) {
        return true;
      }
    }
    return false;
  }, [eventTypePrefix, orderedEvents, stepFilter]);

  const totalMatching = page?.total_matching ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + (page?.events.length ?? 0) < totalMatching;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-52 space-y-1">
          <label
            htmlFor="event-category-filter"
            className="block text-xs font-medium text-[var(--text-secondary)]"
          >
            Category (server-side)
          </label>
          <Select
            id="event-category-filter"
            value={eventTypePrefix}
            onChange={(e) => {
              onChangeOffset(0);
              onChangeEventTypePrefix(e.target.value);
            }}
          >
            {EVENT_PREFIX_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </Select>
        </div>

        <div className="w-48 space-y-1">
          <label
            htmlFor="event-step-filter"
            className="block text-xs font-medium text-[var(--text-secondary)]"
          >
            Step (server-side)
          </label>
          <Select
            id="event-step-filter"
            value={stepFilter}
            onChange={(e) => {
              onChangeOffset(0);
              onChangeStepFilter(e.target.value);
            }}
          >
            <option value="">All steps</option>
            {knownStepIds.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </Select>
        </div>

        <div className="relative min-w-[200px] flex-1 space-y-1">
          <label
            htmlFor="event-local-search"
            className="block text-xs font-medium text-[var(--text-secondary)]"
          >
            Search loaded page
          </label>
          <div className="relative">
            <Search
              className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[var(--text-muted)]"
              aria-hidden="true"
            />
            <Input
              id="event-local-search"
              type="search"
              value={localSearch}
              onChange={(e) => setLocalSearch(e.target.value)}
              placeholder="Filter loaded events by type, step, payload"
              className="pl-8"
            />
          </div>
        </div>
      </div>

      {hasSequenceGap ? (
        <p className="rounded-[var(--radius-sm)] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-3 py-1.5 text-xs text-[var(--status-warning-fg)]">
          Note: sequence gap detected within the loaded event slice. History may be partial.
        </p>
      ) : null}

      {isLoading ? (
        <LoadingSkeleton rows={6} />
      ) : isError ? (
        <ErrorState
          title="Unable to load execution events"
          message={error instanceof StudioApiError ? error.message : "Event query failed."}
          code={error instanceof StudioApiError ? error.code : undefined}
          requestId={error instanceof StudioApiError ? error.requestId : undefined}
          onRetry={onRetry}
        />
      ) : filteredEvents.length === 0 ? (
        <EmptyState
          title="No matching execution events"
          description={
            localSearch.trim()
              ? "No event on the currently loaded page matches your search term."
              : "No persisted events match the selected server-side filters."
          }
        />
      ) : (
        <>
          <div className="divide-y divide-[var(--border-subtle)] rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            {filteredEvents.map((ev) => {
              const cat = getEventCategory(ev.event_type);
              const isExpanded = expandedEventId === ev.event_id;
              const isStepSelected = Boolean(ev.step_id && ev.step_id === selectedStepId);
              return (
                <div
                  key={ev.event_id}
                  className={`px-3.5 py-2.5 text-xs transition-colors ${
                    isStepSelected ? "bg-[var(--accent-soft)]/50" : "hover:bg-[var(--bg-canvas)]"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setExpandedEventId(isExpanded ? null : ev.event_id)}
                        aria-expanded={isExpanded}
                        aria-label={`Toggle payload for event sequence ${ev.sequence}`}
                        className="inline-flex h-5 w-5 items-center justify-center rounded text-[var(--text-muted)] hover:bg-[var(--bg-surface-muted)]"
                      >
                        {isExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                        )}
                      </button>

                      <span className="rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--text-primary)]">
                        #{ev.sequence}
                      </span>

                      <button
                        type="button"
                        onClick={() => onSelectEvent(ev)}
                        className="font-mono text-xs font-medium text-[var(--text-primary)] hover:text-[var(--accent)] hover:underline"
                      >
                        {ev.event_type}
                      </button>

                      <span className="rounded border border-[var(--border-subtle)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                        {EVENT_CATEGORY_LABELS[cat]}
                      </span>

                      {ev.step_id ? (
                        <button
                          type="button"
                          onClick={() => onSelectEvent(ev)}
                          className="rounded bg-[var(--accent-soft)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--accent)] hover:underline"
                        >
                          step:{ev.step_id}
                        </button>
                      ) : null}

                      {ev.attempt_id ? (
                        <CodeId value={ev.attempt_id} head={6} tail={4} label="attempt ID" />
                      ) : null}
                    </div>

                    <span className="whitespace-nowrap font-mono text-[11px] text-[var(--text-muted)]">
                      {formatTimestamp(ev.timestamp)}
                    </span>
                  </div>

                  {isExpanded ? (
                    <div className="mt-2.5 pl-7">
                      <SafeJsonInspector
                        value={ev.payload}
                        label={`Event #${ev.sequence} payload (redacted)`}
                      />
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-secondary)]">
            <span>
              Ordered by authoritative sequence · Showing{" "}
              <strong className="text-[var(--text-primary)]">
                {totalMatching === 0 ? 0 : offset + 1}–{offset + (page?.events.length ?? 0)}
              </strong>{" "}
              of <strong className="text-[var(--text-primary)]">{totalMatching}</strong> matching
              events
            </span>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={!hasPrev}
                onClick={() => onChangeOffset(Math.max(0, offset - limit))}
              >
                Previous
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={!hasNext}
                onClick={() => onChangeOffset(offset + limit)}
              >
                Next
              </Button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
