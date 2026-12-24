# AgentRuntime Studio — Execution Inspection (Stage 14B)

## Run Inspector Workspace

Route: `/runs/:runId` (`studio/src/features/runs/pages/RunInspectorPage.tsx`).

All inspection endpoints are strictly read-only `GET` requests authorized with the active session's in-memory bearer token:

- `GET /api/v1/runs/{run_id}` (includes additive `workflow_version_id` for deterministic historical pinning)
- `GET /api/v1/workflows/{workflow_version_id}` (cached with `staleTime: Infinity` because definitions are immutable)
- `GET /api/v1/runs/{run_id}/attempts`
- `GET /api/v1/runs/{run_id}/events`
- `GET /api/v1/runs/{run_id}/trace`

## Step Inspector & Attempt History

Component: `studio/src/features/runs/inspector/StepInspectorPanel.tsx`.

- Displays persisted step state (`step_id`, `step_run_id`, `logical_operation_id`, `status`, `attempt_count`, errors, redacted output) alongside declared config from the pinned historical definition.
- Preserves every attempt separately (`attempt_number`, `status`, timestamps, duration, error code/message) and classifies initial attempt, retry, interrupted attempt, recovery re-execution, and ambiguous outcome.
- **Semantic distinctions:**
  - `unknown_outcome` renders in violet (`reconcile`) with a warning banner — never as ordinary failure or success.
  - `skipped` renders neutrally with a dashed node border — distinct from `failed`.
  - `waiting_approval` displays a read-only notice with zero approval/rejection buttons (Stage 14C scope).
  - Unknown future statuses render neutrally — never as green/success.

## Event Timeline

Component: `studio/src/features/events/EventTimelinePanel.tsx`.

- Orders events by authoritative monotonic `sequence`, never solely by timestamp.
- Deduplicates by `event_id` across refreshes and warns if a sequence gap appears in an unfiltered slice.
- Server-side filters: `step_id` and `event_type` category prefix (queries all persisted events in SQLite).
- Client-side search explicitly states it filters only the currently loaded page.
- Clicking an event or its `step:` pill cross-navigates to the Execution Graph tab with the corresponding step and attempt highlighted.

## Safe Payload Inspection

Component: `studio/src/components/ui/SafeJsonInspector.tsx`.

- Renders untrusted strings strictly as inert React text nodes (zero `dangerouslySetInnerHTML`, zero auto-loaded URLs).
- Highlights `[REDACTED]` markers returned by the backend.
- Collapses nested objects/arrays past default depth and truncates long previews (`240` chars, `12` items) with explicit expand toggles.
