# Security Policy

## Scope & Support Status

AgentRuntime (`v0.1.0`, Alpha) is a local-first Python execution engine designed for single-machine development and controlled local execution. It is **not** maintained by a formal enterprise security response team, and it is **not** intended for direct exposure to the public internet.

Please review [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) and [docs/LIMITATIONS.md](docs/LIMITATIONS.md) before deploying or integrating AgentRuntime.

## Explicit Security Boundaries

- **Not an OS sandbox:** Trusted registered Python handlers and local `stdio` MCP server subprocesses execute with the host OS user's permissions.
- **Local loopback API only:** The optional FastAPI REST API binds to `127.0.0.1` by default and uses static bearer tokens (`reader`, `executor`, `operator`). Do not expose it directly to untrusted networks without TLS, external identity management, and rate limiting.
- **Unencrypted local SQLite:** Secret redaction protects diagnostic logs, summaries, trace exports, and error messages. Operational SQLite payloads on disk are **not** encrypted at rest.
- **Advisory metadata fingerprints:** Handler and MCP tool fingerprints detect declared schema/configuration drift; they do not cryptographically prove external binaries or Python function bodies are unchanged.

## Reporting a Vulnerability

If you discover a security vulnerability in AgentRuntime:

1. **Do not** open a public issue containing exploit payloads, credentials, or sensitive data.
2. Report it privately through the repository host's private security advisory / vulnerability reporting feature (if enabled) or contact the repository maintainer directly.
3. Include:
   - Affected version / commit SHA
   - Minimal reproduction steps using synthetic inputs
   - Expected vs. actual behavior and impact

As a solo-maintained open-source alpha project, fixes are provided on a best-effort basis without a guaranteed SLA.
