# AgentRuntime Studio — Security Model (Stage 14A)

## Threat Boundaries & Guarantees

1. **Local-only networking**
   - Vite dev and preview servers bind strictly to `127.0.0.1` (`5173` / `4173`).
   - Backend FastAPI server remains bound to `127.0.0.1:8000` with CORS disabled by default.
   - All browser requests use relative same-origin paths (`/api/...`, `/health`) forwarded by a trusted server-side proxy target configured outside the browser bundle.

2. **Bearer-token lifecycle**
   - Tokens are supplied manually at runtime via `ConnectPanel`.
   - Tokens are stored **only in React memory** (`useRef`).
   - Tokens are **never** written to:
     - `localStorage` or `sessionStorage`
     - URLs or query parameters (also rejected by backend with `401 TOKEN_IN_QUERY_FORBIDDEN`)
     - cookies (`credentials: "omit"`)
     - console logs, test artifacts, or screenshots
     - Vite public env vars (`VITE_*`) or committed `.env` files
   - Refreshing or closing the browser tab clears the token immediately.

3. **Backend authorization authority**
   - The backend remains the sole authority for authentication and RBAC (`reader`, `executor`, `operator`).
   - Studio never assumes a user is authenticated until `GET /api/v1/runtime/status` returns `200 OK`.
   - Because the API lacks a `/api/v1/auth/me` endpoint, Studio never infers or displays a fabricated user role or actor ID.
   - Hiding future mutation buttons is UX clarity only, never a security boundary.

4. **Session & cache isolation**
   - Disconnecting or replacing a token immediately clears `tokenRef`, cancels in-flight authenticated requests, removes all `["session", ...]` entries from TanStack Query's cache, and increments `sessionId`.
   - A `401 Unauthorized` response on any authenticated query triggers automatic disconnect and cache purge.

5. **Safe diagnostics & read-only Stage 14A**
   - Stage 14A issues **only HTTP `GET` requests** (verified by unit and Playwright cross-stack tests).
   - `parseRuntimeStatus()` strips the raw `database_path` string before returning data to UI components so absolute local filesystem paths are not exposed in the Diagnostics screen.
   - Provider credentials, environment secrets, raw `Authorization` headers, and stack traces are never rendered.

## Explicit Non-Goals & Limitations

- Studio is a local developer workbench, **not** a multi-tenant public web application.
- Memory-only auth requires re-entering the bearer token after each page reload (intentional trade-off to avoid persistent token storage in Stage 14A).
- Static bearer tokens have no built-in expiration/rotation UI; token revocation is handled server-side by restarting the local API with updated env vars.
- Browser-side code running inside the same origin (e.g., XSS via malicious extensions or compromised dependencies) could still read in-memory values; keep npm dependencies minimal and pinned via `package-lock.json`.
