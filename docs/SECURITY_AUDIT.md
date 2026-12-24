# Security Audit (Stage 12)

## Scope & Threat-Model Boundary

AgentRuntime is a **local-first execution engine**. Security controls enforce runtime dispatch authorization, approval binding, path confinement, secret redaction in diagnostics, and loopback API RBAC. They are **not** an OS sandbox, **not** an encrypted database vault, and **not** hardened for direct public internet exposure.

## Verified Security Controls

| Control | Test Evidence | Result |
|---------|---------------|--------|
| Default-deny policy & explicit `DENY` overrides `ALLOW` | `tests/security/test_security_and_approvals.py`, `test_stage12_policy_explicit_deny_precedence` | PASS (`0` handler invocations) |
| Persistent approval binding & concurrent single-winner decision | `test_stage12_real_subprocess_kill_during_approval_wait`, `test_stage12_concurrent_approval_decisions_single_winner` | PASS |
| Filesystem parent traversal (`../`, `..\\`), sibling prefix confusion, absolute path & read-only write denial | `test_stage12_filesystem_guard_traversal_and_prefix_confusion` | PASS |
| Canary secret redaction in text, nested dicts, and exceptions | `test_stage12_secret_redaction_canaries` | PASS |
| Loopback API: query-param token rejection (`401`), RBAC (`403`), oversized body (`413`), secret-free error responses | `test_stage12_api_rbac_forged_actor_and_query_token_rejected`, `tests/integration/test_stage10_closure.py` | PASS |
| MCP tool allowlist, schema change blocking, full fingerprint binding, zero unauthorized calls | `tests/integration/test_mcp_integration.py` | PASS |
| Replay isolation (tripwire handlers never called, DB SHA-256 unchanged) | `test_stage12_future_schema_rejected_and_replay_tripwire` | PASS |

## Explicitly Out of Scope (Not Claimed)

- OS-level sandboxing of trusted Python handlers or local MCP server subprocesses.
- Encryption at rest for operational SQLite payloads.
- Elimination of concurrent external-process filesystem TOCTOU races after `Path.resolve()`.
- Cryptographic proof that an external executable or Python function body is unchanged beyond declared fingerprints/schemas.
- Public internet deployment without TLS, external identity management, and rate limiting.
