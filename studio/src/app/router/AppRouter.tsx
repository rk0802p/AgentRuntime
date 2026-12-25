import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "@/app/layouts/AppShell";
import { OverviewPage } from "@/features/overview/OverviewPage";
import { WorkflowsPage } from "@/features/workflows/WorkflowsPage";
import { RunsPage } from "@/features/runs/RunsPage";
import { DiagnosticsPage } from "@/features/diagnostics/DiagnosticsPage";
import { LoadingSkeleton } from "@/components/ui/States";

// Lazy-load graph, execution inspector, approvals & tools routes to keep initial bundle lean.
const WorkflowDetailPage = lazy(() =>
  import("@/features/workflows/pages/WorkflowDetailPage").then((m) => ({
    default: m.WorkflowDetailPage,
  })),
);
const RunInspectorPage = lazy(() =>
  import("@/features/runs/pages/RunInspectorPage").then((m) => ({
    default: m.RunInspectorPage,
  })),
);
const ApprovalsPage = lazy(() =>
  import("@/features/approvals/ApprovalsPage").then((m) => ({
    default: m.ApprovalsPage,
  })),
);
const ToolsPage = lazy(() =>
  import("@/features/tools/ToolsPage").then((m) => ({
    default: m.ToolsPage,
  })),
);

export function AppRouter() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<OverviewPage />} />
          <Route path="workflows" element={<WorkflowsPage />} />
          <Route
            path="workflows/:workflowId"
            element={
              <Suspense fallback={<LoadingSkeleton rows={6} />}>
                <WorkflowDetailPage />
              </Suspense>
            }
          />
          <Route path="runs" element={<RunsPage />} />
          <Route
            path="runs/:runId"
            element={
              <Suspense fallback={<LoadingSkeleton rows={6} />}>
                <RunInspectorPage />
              </Suspense>
            }
          />
          <Route
            path="approvals"
            element={
              <Suspense fallback={<LoadingSkeleton rows={6} />}>
                <ApprovalsPage />
              </Suspense>
            }
          />
          <Route
            path="tools"
            element={
              <Suspense fallback={<LoadingSkeleton rows={5} />}>
                <ToolsPage />
              </Suspense>
            }
          />
          <Route path="diagnostics" element={<DiagnosticsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
