# Threat Model

## Security Boundary Statement

**AgentRuntime is NOT an operating-system sandbox.**

Python functions and external MCP server processes execute with the privileges of the OS user running AgentRuntime. Application-level tool policies govern what the runtime *dispatches* through its managed gateway; they cannot contain arbitrary malicious code inside a trusted Python handler or external server process. Only trusted, explicitly configured integrations should be registered in v1.

## Protected Assets

1. Host filesystem outside explicitly allowed tool roots.
2. Environment variables, API keys, and credentials.
3. Integrity of persisted execution state, event logs, and approval audit trails.
4. Bounded local compute, memory, and model API budgets.
5. External systems reachable via registered tools and MCP servers.

## Threat Scenarios & Planned Mitigations

| Threat | Mitigation Strategy | Status |
|--------|---------------------|--------|
| Model invokes unregistered tool | Default-deny policy; reject before dispatch | Implemented (Stage 6–7) |
| Tool output contains prompt injection | Tool outputs are untrusted data; cannot alter policies or permissions | Implemented (Stage 6–7) |
| Model requests sensitive env vars | No generic env/shell tool; redaction in logs/events/telemetry | Implemented (Stage 6) |
| Path traversal in file tools | Canonicalize paths (`Path.resolve()` + `relative_to()`) and enforce `allowed_roots` | Implemented (Stage 6) |
| Symlink escape in file tools | Resolve real paths before boundary checks (TOCTOU limitation documented) | Implemented (Stage 6) |
| Tampered arguments after approval | Approval binds to full canonical unredacted argument hash + full policy SHA-256 | Implemented (Stage 6) |
| Untrusted tool falsely claims read-only | Side-effect classification is configured by trusted developers only | Implemented (Stage 6 & 8) |
| Replayed execution triggers live tool | Replay engine is strictly isolated from live adapters and handlers (`read_only=True` DB) | Implemented (Stage 9) |
| Secrets leak into logs/telemetry | Centralized redaction filter for strings, nested dicts/lists, and exceptions | Implemented (Stage 6) |
| Oversized tool/model response OOM | Configurable post-receipt max argument/result/context sizes | Implemented (Stage 6–7) |
| Untrusted MCP server exposes dangerous tools | Discovery != authorization; explicit registration, allowlists & full SHA-256 schema fingerprint verification | Implemented (Stage 8) |
| Arbitrary YAML code execution | Strict JSON only; no eval, exec, or dynamic imports | Implemented (Stage 1) |
| Expired/rejected approval reused | Persist expiry and status; atomic single-winner transitions; checked pre-dispatch | Implemented (Stage 6) |
| Runaway agent loop / unbounded spend | Persistent call, iteration, repeated-tool, invalid-response, and context budgets | Implemented (Stage 7) |
| Unauthorized provider redirection | Explicit provider registry; trusted credentials only; no URLs from model output | Implemented (Stage 7) |
| Unauthorized HTTP API access / privilege escalation | Server-side bearer tokens (`hmac.compare_digest`), RBAC (`reader`/`executor`/`operator`), no query-param tokens, strict schemas forbid spoofed `decided_by`, CORS disabled by default, loopback `127.0.0.1` binding | Implemented (Stage 10) |
| Oversized HTTP request DoS | Actual body-byte limit middleware (`413`) independent of `Content-Length` header | Implemented (Stage 10) |

## Explicitly Out of Scope

- Kernel/OS-level sandboxing of untrusted Python code or arbitrary child processes.
- Defending against a malicious user with direct write access to the host SQLite database.
- Multi-tenant authentication/RBAC for internet-exposed deployments (API binds to `127.0.0.1` by default).
- Guaranteeing that a live remote LLM provider will never hallucinate or return unsafe prose.
