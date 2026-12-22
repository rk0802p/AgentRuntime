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

| Threat | Mitigation Strategy | Stage |
|--------|---------------------|-------|
| Model invokes unregistered tool | Default-deny policy; reject before dispatch | Stage 6 |
| Tool output contains prompt injection | Tool outputs are untrusted data; cannot alter policies or permissions | Stage 6–7 |
| Model requests sensitive env vars | No generic env/shell tool; redaction in logs/events/telemetry | Stage 6 |
| Path traversal in file tools | Canonicalize paths and enforce `allowed_roots` on provided file tools | Stage 6 |
| Symlink escape in file tools | Resolve real paths before boundary checks | Stage 6 |
| Tampered arguments after approval | Approval binds to canonical argument hash; revalidated pre-dispatch | Stage 6 |
| Untrusted tool falsely claims read-only | Side-effect classification is configured by trusted developers only | Stage 6, 8 |
| Replayed execution triggers live tool | Replay engine is strictly isolated from live adapters and handlers | Stage 9 |
| Secrets leak into logs/telemetry | Redaction filter + metadata-only recording policy by default | Stage 6, 9 |
| Oversized tool/model response OOM | Enforce configurable max response/artifact sizes | Stage 6–7 |
| Untrusted MCP server exposes dangerous tools | Discovery != authorization; explicit registration & schema verification | Stage 8 |
| Arbitrary YAML code execution | Safe YAML parsing / JSON only; no eval or dynamic imports | Stage 1 |
| Expired/rejected approval reused | Persist expiry and status; check immediately before dispatch | Stage 6 |

## Explicitly Out of Scope

- Kernel/OS-level sandboxing of untrusted Python code or arbitrary child processes.
- Defending against a malicious user with direct write access to the host SQLite database.
- Multi-tenant authentication/RBAC for internet-exposed deployments (API binds to `127.0.0.1` by default).
- Guaranteeing that a live remote LLM provider will never hallucinate or return unsafe prose.
