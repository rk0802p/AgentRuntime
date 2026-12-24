import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import {
  GitBranch,
  History,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Menu,
  RefreshCw,
  ShieldAlert,
  Stethoscope,
  Wrench,
  X,
} from "lucide-react";
import { useAuth } from "@/features/auth/AuthContext";
import { useRuntimeHealthQuery } from "@/lib/query/hooks";
import { Button } from "@/components/ui/Button";
import { StatusBadge } from "@/components/ui/StatusBadge";

const PRIMARY_NAV = [
  { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/workflows", label: "Workflows", icon: GitBranch, end: false },
  { to: "/runs", label: "Runs", icon: ListChecks, end: false },
  { to: "/diagnostics", label: "Diagnostics", icon: Stethoscope, end: false },
] as const;

const FUTURE_NAV = [
  { label: "Approvals", icon: ShieldAlert, tag: "14C" },
  { label: "Replay", icon: History, tag: "14C" },
  { label: "Tools", icon: Wrench, tag: "Planned" },
] as const;

function getPageTitle(pathname: string): string {
  if (pathname === "/") return "Overview";
  if (pathname === "/workflows") return "Workflows";
  if (pathname.startsWith("/workflows/")) return "Workflow Detail";
  if (pathname === "/runs") return "Runs";
  if (pathname.startsWith("/runs/")) return "Run Inspector";
  if (pathname === "/diagnostics") return "Diagnostics";
  return "AgentRuntime Studio";
}

export function AppShell() {
  const location = useLocation();
  const queryClient = useQueryClient();
  const { isAuthenticated, disconnect, sessionId } = useAuth();
  const healthQuery = useRuntimeHealthQuery();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const pageTitle = getPageTitle(location.pathname);
  const runtimeHealthy = healthQuery.data?.status === "ok";
  const runtimeVersion = healthQuery.data?.version;

  function handleRefresh() {
    void queryClient.invalidateQueries({ queryKey: ["runtime", "health"] });
    if (isAuthenticated) {
      void queryClient.invalidateQueries({ queryKey: ["session", sessionId] });
    }
  }

  const sidebarContent = (
    <div className="flex h-full flex-col">
      <div className="flex h-14 items-center justify-between border-b border-[var(--border-subtle)] px-4">
        <div className="flex items-center gap-2.5">
          <div className="flex h-7 w-7 items-center justify-center rounded-[var(--radius-sm)] bg-[var(--accent)] text-xs font-bold text-[var(--text-inverse)]">
            AR
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold text-[var(--text-primary)]">AgentRuntime</div>
            <div className="text-[11px] text-[var(--text-muted)]">Studio · Stage 14B</div>
          </div>
        </div>
        <button
          type="button"
          className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-sm)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] lg:hidden"
          onClick={() => setMobileMenuOpen(false)}
          aria-label="Close navigation menu"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      <nav aria-label="Primary navigation" className="flex-1 space-y-5 overflow-y-auto px-3 py-4">
        <div className="space-y-0.5">
          <p className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
            Runtime
          </p>
          {PRIMARY_NAV.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                onClick={() => setMobileMenuOpen(false)}
                className={({ isActive }) =>
                  `flex items-center gap-2.5 rounded-[var(--radius-sm)] px-2.5 py-2 text-sm font-medium transition-colors duration-[var(--motion-fast)] ${
                    isActive
                      ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                      : "text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] hover:text-[var(--text-primary)]"
                  }`
                }
              >
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>{item.label}</span>
              </NavLink>
            );
          })}
        </div>

        <div className="space-y-0.5">
          <p className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
            Future Stages
          </p>
          {FUTURE_NAV.map((item) => {
            const Icon = item.icon;
            return (
              <div
                key={item.label}
                aria-disabled="true"
                className="flex cursor-not-allowed items-center justify-between rounded-[var(--radius-sm)] px-2.5 py-1.5 text-sm text-[var(--text-muted)] opacity-75"
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>{item.label}</span>
                </span>
                <span className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                  {item.tag}
                </span>
              </div>
            );
          })}
        </div>
      </nav>

      <div className="border-t border-[var(--border-subtle)] p-3 text-xs text-[var(--text-muted)]">
        <div className="flex items-center justify-between">
          <span>Read-only inspection</span>
          <span className="font-mono">{runtimeVersion ? `v${runtimeVersion}` : "offline"}</span>
        </div>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      {/* Desktop sidebar */}
      <aside className="hidden w-60 shrink-0 border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] lg:block">
        <div className="sticky top-0 h-screen">{sidebarContent}</div>
      </aside>

      {/* Mobile sidebar drawer */}
      {mobileMenuOpen ? (
        <div className="fixed inset-0 z-[var(--z-sidebar)] flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/25"
            aria-hidden="true"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="relative z-10 h-full w-64 border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] shadow-lg">
            {sidebarContent}
          </aside>
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-[var(--z-sticky)] flex h-14 items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-sm)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-muted)] lg:hidden"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open navigation menu"
            >
              <Menu className="h-4.5 w-4.5" aria-hidden="true" />
            </button>
            <h1 className="truncate text-base font-semibold text-[var(--text-primary)]">
              {pageTitle}
            </h1>
          </div>

          <div className="flex shrink-0 items-center gap-2 sm:gap-3">
            {healthQuery.isLoading ? (
              <StatusBadge label="Checking…" tone="neutral" icon="none" />
            ) : runtimeHealthy ? (
              <StatusBadge label="Runtime Online" tone="success" />
            ) : (
              <StatusBadge label="Runtime Offline" tone="danger" />
            )}

            <span className="hidden text-xs text-[var(--text-secondary)] md:inline">
              {isAuthenticated ? "Session active" : "Not connected"}
            </span>

            <Button
              size="sm"
              variant="ghost"
              onClick={handleRefresh}
              aria-label="Refresh runtime data"
              title="Refresh"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">Refresh</span>
            </Button>

            {isAuthenticated ? (
              <Button size="sm" variant="secondary" onClick={() => disconnect()}>
                <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">Disconnect</span>
              </Button>
            ) : null}
          </div>
        </header>

        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
