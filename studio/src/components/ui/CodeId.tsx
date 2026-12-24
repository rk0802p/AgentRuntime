import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { shortenId } from "@/lib/formatting/format";

interface CodeIdProps {
  value: string;
  shorten?: boolean;
  head?: number;
  tail?: number;
  label?: string;
}

/**
 * Monospace technical identifier with optional truncation and click-to-copy.
 */
export function CodeId({ value, shorten = true, head, tail, label = "identifier" }: CodeIdProps) {
  const [copied, setCopied] = useState(false);
  const display = shorten ? shortenId(value, head, tail) : value;

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard may be unavailable in restricted contexts; keep full value in title.
    }
  }

  return (
    <span className="inline-flex items-center gap-1" title={value}>
      <code className="whitespace-nowrap rounded bg-[var(--bg-surface-muted)] px-1.5 py-0.5 font-mono text-xs text-[var(--text-primary)]">
        {display}
      </code>
      <button
        type="button"
        onClick={() => void handleCopy()}
        aria-label={copied ? `Copied ${label}` : `Copy ${label} ${value}`}
        className="inline-flex h-6 w-6 items-center justify-center rounded text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
      >
        {copied ? (
          <Check className="h-3.5 w-3.5 text-[var(--status-success-fg)]" aria-hidden="true" />
        ) : (
          <Copy className="h-3.5 w-3.5" aria-hidden="true" />
        )}
      </button>
    </span>
  );
}
