/**
 * Studio configuration constants.
 *
 * Uses relative paths by default so browser requests stay same-origin through
 * the local Vite proxy (or a local reverse proxy serving the built app).
 * No API secrets or bearer tokens are ever read from Vite environment variables.
 */
export const STUDIO_CONFIG = {
  apiBaseUrl: "",
  defaultRequestTimeoutMs: 10_000,
  defaultPageSize: 20,
  maxPageSize: 200,
  polling: {
    healthMs: 15_000,
    activeRunsMs: 5_000,
    overviewMetricsMs: 10_000,
    workflowsStaleMs: 60_000,
    runsStaleMs: 5_000,
  },
} as const;
