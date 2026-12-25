# AgentRuntime Studio — Persistent Approvals (`Stage 14C`)

The Approval Inbox (`/approvals`) displays persisted human-in-the-loop approval requests stored in SQLite (`approval_requests`).

## Security & Binding Guarantees

- **Server-derived actor identity:** `POST /api/v1/approvals/{approval_id}/decision` never accepts a browser-supplied `decided_by` field. The backend derives `decided_by` strictly from the verified bearer token (`AuthPrincipal.actor_id`).
- **Role enforcement:** `reader` and `executor` roles can inspect approval records (`GET /api/v1/approvals`, `GET /api/v1/approvals/{id}`), but only `operator` credentials can approve or reject (`403 FORBIDDEN` otherwise).
- **Immutable request binding:** Requested arguments are read-only and redacted (`arguments_redacted`). The UI never allows editing arguments during review. Every decision remains bound to the persisted `argument_hash`, `logical_operation_id`, `policy_id`, and `policy_version`.
- **Approval ≠ Execution:** Approving a request transitions only the approval record (and associated gate check). It does **not** automatically resume the workflow; operators explicitly start/resume execution afterward.
- **Atomic concurrent decisions:** Two operators clicking Approve/Reject simultaneously are serialized by SQLite's atomic decision transaction (`decide_approval_atomic`). Conflicts return HTTP `409`, and Studio refreshes the authoritative approval record.

## Historical & Filtered Views

`GET /api/v1/approvals` defaults to `status=requested` for full backward compatibility with existing callers, and accepts `status=all|requested|approved|rejected|expired|cancelled` with bounded `limit` and `offset` pagination for the Approval Inbox.
