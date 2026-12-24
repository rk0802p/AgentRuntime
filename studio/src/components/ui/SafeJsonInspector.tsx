import { useState } from "react";
import { Check, ChevronDown, ChevronRight, Copy } from "lucide-react";

const MAX_DEFAULT_ITEMS = 12;
const MAX_STRING_PREVIEW = 240;

interface SafeJsonInspectorProps {
  value: unknown;
  label?: string;
  defaultOpenDepth?: number;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function RedactedMarker({ text }: { text: string }) {
  return (
    <span className="rounded bg-[var(--status-warning-bg)] px-1 py-0.5 font-mono text-[11px] text-[var(--status-warning-fg)]">
      {text}
    </span>
  );
}

function JsonNode({
  value,
  depth,
  defaultOpenDepth,
  name,
}: {
  value: unknown;
  depth: number;
  defaultOpenDepth: number;
  name?: string;
}) {
  const [open, setOpen] = useState(depth < defaultOpenDepth);
  const [showAll, setShowAll] = useState(false);

  const keyPrefix =
    name !== undefined ? <span className="text-[var(--text-secondary)]">{name}: </span> : null;

  if (value === null) {
    return (
      <div className="font-mono text-xs leading-5">
        {keyPrefix}
        <span className="italic text-[var(--text-muted)]">null</span>
      </div>
    );
  }

  if (value === undefined) {
    return (
      <div className="font-mono text-xs leading-5">
        {keyPrefix}
        <span className="italic text-[var(--text-muted)]">undefined</span>
      </div>
    );
  }

  if (typeof value === "boolean" || typeof value === "number") {
    return (
      <div className="font-mono text-xs leading-5">
        {keyPrefix}
        <span className="text-[var(--accent)]">{String(value)}</span>
      </div>
    );
  }

  if (typeof value === "string") {
    const isRedacted = value.includes("[REDACTED");
    const isTruncated = value.length > MAX_STRING_PREVIEW && !showAll;
    const display = isTruncated ? `${value.slice(0, MAX_STRING_PREVIEW)}…` : value;
    return (
      <div className="break-words font-mono text-xs leading-5">
        {keyPrefix}
        {isRedacted ? (
          <RedactedMarker text={display} />
        ) : (
          <span className="text-[var(--status-success-fg)]">&quot;{display}&quot;</span>
        )}
        {value.length > MAX_STRING_PREVIEW ? (
          <button
            type="button"
            onClick={() => setShowAll((prev) => !prev)}
            className="ml-1.5 font-sans text-[11px] text-[var(--accent)] hover:underline"
          >
            {showAll ? "Collapse" : `Show all (${value.length} chars)`}
          </button>
        ) : null}
      </div>
    );
  }

  if (Array.isArray(value)) {
    if (value.length === 0) {
      return (
        <div className="font-mono text-xs leading-5">
          {keyPrefix}
          <span className="text-[var(--text-muted)]">[]</span>
        </div>
      );
    }
    const visible = showAll ? value : value.slice(0, MAX_DEFAULT_ITEMS);
    return (
      <div>
        <button
          type="button"
          onClick={() => setOpen((prev) => !prev)}
          className="inline-flex items-center gap-1 font-mono text-xs leading-5 text-[var(--text-primary)] hover:text-[var(--accent)]"
        >
          {open ? (
            <ChevronDown className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
          )}
          {keyPrefix}
          <span className="text-[var(--text-muted)]">Array({value.length})</span>
        </button>
        {open ? (
          <div className="ml-3 border-l border-[var(--border-subtle)] pl-3">
            {visible.map((item: unknown, idx) => (
              <JsonNode
                key={idx}
                name={String(idx)}
                value={item}
                depth={depth + 1}
                defaultOpenDepth={defaultOpenDepth}
              />
            ))}
            {value.length > MAX_DEFAULT_ITEMS ? (
              <button
                type="button"
                onClick={() => setShowAll((prev) => !prev)}
                className="mt-1 font-sans text-[11px] text-[var(--accent)] hover:underline"
              >
                {showAll
                  ? "Show fewer items"
                  : `Show remaining ${value.length - MAX_DEFAULT_ITEMS} items`}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  if (isPlainObject(value)) {
    const entries = Object.entries(value);
    if (entries.length === 0) {
      return (
        <div className="font-mono text-xs leading-5">
          {keyPrefix}
          <span className="text-[var(--text-muted)]">{"{}"}</span>
        </div>
      );
    }
    const visible = showAll ? entries : entries.slice(0, MAX_DEFAULT_ITEMS);
    return (
      <div>
        <button
          type="button"
          onClick={() => setOpen((prev) => !prev)}
          className="inline-flex items-center gap-1 font-mono text-xs leading-5 text-[var(--text-primary)] hover:text-[var(--accent)]"
        >
          {open ? (
            <ChevronDown className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
          )}
          {keyPrefix}
          <span className="text-[var(--text-muted)]">{`{${entries.length} ${entries.length === 1 ? "key" : "keys"}}`}</span>
        </button>
        {open ? (
          <div className="ml-3 border-l border-[var(--border-subtle)] pl-3">
            {visible.map(([k, v]) => (
              <JsonNode
                key={k}
                name={k}
                value={v}
                depth={depth + 1}
                defaultOpenDepth={defaultOpenDepth}
              />
            ))}
            {entries.length > MAX_DEFAULT_ITEMS ? (
              <button
                type="button"
                onClick={() => setShowAll((prev) => !prev)}
                className="mt-1 font-sans text-[11px] text-[var(--accent)] hover:underline"
              >
                {showAll
                  ? "Show fewer keys"
                  : `Show remaining ${entries.length - MAX_DEFAULT_ITEMS} keys`}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <div className="font-mono text-xs leading-5">
      {keyPrefix}
      <span className="text-[var(--text-secondary)]">
        {typeof value === "symbol" || typeof value === "bigint"
          ? value.toString()
          : "[unserializable]"}
      </span>
    </div>
  );
}

/**
 * Safe structured JSON viewer: renders all values strictly as inert text nodes
 * (no HTML injection, no auto-loaded links, bounded expansion, redacted marker awareness).
 */
export function SafeJsonInspector({
  value,
  label = "JSON payload",
  defaultOpenDepth = 2,
}: SafeJsonInspectorProps) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(JSON.stringify(value, null, 2));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  }

  return (
    <div className="rounded-[var(--radius-md)] border border-[var(--border-subtle)] bg-[var(--bg-canvas)]">
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-3 py-1.5">
        <span className="text-[11px] font-medium text-[var(--text-secondary)]">{label}</span>
        <button
          type="button"
          onClick={() => void handleCopy()}
          aria-label={copied ? `Copied ${label}` : `Copy ${label}`}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
        >
          {copied ? (
            <>
              <Check className="h-3 w-3 text-[var(--status-success-fg)]" aria-hidden="true" />
              <span>Copied</span>
            </>
          ) : (
            <>
              <Copy className="h-3 w-3" aria-hidden="true" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>
      <div className="max-h-72 overflow-auto p-3">
        <JsonNode value={value} depth={0} defaultOpenDepth={defaultOpenDepth} />
      </div>
    </div>
  );
}
