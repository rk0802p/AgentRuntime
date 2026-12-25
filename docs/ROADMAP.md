# AgentRuntime Roadmap

## Milestones

| Milestone | Stages | Outcome |
|-----------|--------|---------|
| 1 — Functional engine | 0–3 | Validated workflows execute and persist across restarts |
| 2 — Durable engine | 4–5 | Interrupted runs recover safely with bounded retries and idempotency |
| 3 — AI infrastructure | 6–8 | Model-driven workflows and MCP tools under policy, approval, and budget controls |
| 4 — Developer product | 9–11 | Observability, replay, SDK, CLI, API, and reference workflows |
| 5 — Portfolio release | 12–13 | Fault injection, benchmarks, CI, packaging, and release verification |
| Optional stretch | 14 | Visual dashboard and optional framework adapters |

## Stage Checklist

- [x] **Stage 0** — Repository initialization and technical specification
- [x] **Stage 1** — Domain models and execution contracts
- [x] **Stage 2** — Deterministic execution engine
- [x] **Stage 3** — Durable persistence and transactional event store
- [x] **Stage 4** — Crash recovery and resumable execution
- [x] **Stage 5** — Reliability middleware, deadlines, and idempotency
- [x] **Stage 6** — Tool security and human-in-the-loop approvals
- [x] **Stage 7** — LLM provider abstraction and bounded agent execution
- [x] **Stage 8** — MCP client and server integration
- [x] **Stage 9** — Event inspection, observability, and execution replay
- [x] **Stage 10** — Python SDK, CLI, and local REST API
- [x] **Stage 11** — Realistic reference workflows
- [x] **Stage 12** — Reliability testing, fault injection, and performance benchmarks
- [x] **Stage 13** — Documentation, packaging, and release
- [x] **Stage 14** — Optional visual dashboard and framework integrations
  - [x] **Stage 14A** — Local operations dashboard foundation (**AgentRuntime Studio**)
  - [x] **Stage 14B** — Interactive workflow DAG visualization, step/attempt inspector, event timeline & trace waterfall
  - [x] **Stage 14C** — Persistent approval inbox, run controls & replay verification UI
  - [x] **Stage 14D** — UX/accessibility polish, local demo launcher, CI & portfolio documentation

## Out of Scope for v1

- Kubernetes deployment or distributed execution clusters
- Multi-tenant cloud services, billing, or authentication infrastructure
- Model training, fine-tuning, or local LLM hosting
- Full no-code visual workflow builder
- Arbitrary execution of untrusted code (OS-level sandboxing)
- Universal exactly-once side-effect guarantees across external services
