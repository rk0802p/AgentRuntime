import { useState } from "react";
import type { SyntheticEvent } from "react";
import { KeyRound, ShieldCheck } from "lucide-react";
import { useAuth } from "./AuthContext";
import { Button } from "@/components/ui/Button";
import { PasswordInput } from "@/components/ui/Inputs";
import { Notice } from "@/components/ui/States";

export function ConnectPanel({ onConnected }: { onConnected?: () => void }) {
  const { connect, isConnecting, authError, clearAuthError } = useAuth();
  const [token, setToken] = useState("");

  async function handleSubmit(event: SyntheticEvent<HTMLFormElement>) {
    event.preventDefault();
    const ok = await connect(token);
    if (ok) {
      setToken("");
      onConnected?.();
    }
  }

  return (
    <div className="mx-auto max-w-lg rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 shadow-[var(--shadow-xs)]">
      <div className="flex items-start gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[var(--radius-md)] bg-[var(--accent-soft)] text-[var(--accent)]">
          <KeyRound className="h-4.5 w-4.5" aria-hidden="true" />
        </div>
        <div>
          <h2 className="text-base font-semibold text-[var(--text-primary)]">
            Connect to Local Runtime
          </h2>
          <p className="mt-1 text-sm text-[var(--text-secondary)]">
            Supply a local AgentRuntime bearer token to inspect workflows, runs, and diagnostics.
            Credentials are validated against the API and kept in memory only.
          </p>
        </div>
      </div>

      <form onSubmit={(e) => void handleSubmit(e)} className="mt-5 space-y-4">
        <div className="space-y-1.5">
          <label
            htmlFor="runtime-bearer-token"
            className="block text-xs font-medium text-[var(--text-primary)]"
          >
            Bearer token
          </label>
          <PasswordInput
            id="runtime-bearer-token"
            value={token}
            onChange={(e) => {
              setToken(e.target.value);
              if (authError) {
                clearAuthError();
              }
            }}
            placeholder="Paste local reader, executor, or operator token"
            disabled={isConnecting}
            required
          />
        </div>

        {authError ? (
          <Notice tone="danger" title="Connection failed">
            <p>{authError.message}</p>
            <p className="mt-1 font-mono text-[11px] opacity-80">
              {authError.code}
              {authError.status ? ` (HTTP ${authError.status})` : ""}
              {authError.requestId ? ` · ${authError.requestId}` : ""}
            </p>
          </Notice>
        ) : null}

        <div className="flex items-center justify-between gap-3 pt-1">
          <span className="inline-flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
            Not saved to browser storage
          </span>
          <Button type="submit" variant="primary" disabled={isConnecting || !token.trim()}>
            {isConnecting ? "Verifying…" : "Connect"}
          </Button>
        </div>
      </form>
    </div>
  );
}
