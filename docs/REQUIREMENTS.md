# Requirements Traceability Matrix

A requirement is marked complete only when both implementation evidence and automated verification evidence exist.

| ID | Requirement | Stage | Implementation | Verification | Status |
|----|-------------|-------|----------------|--------------|--------|
| R01 | Typed workflow validation | 1 | `src/agentruntime/models/workflow.py`, `src/agentruntime/core/workflow.py`, `src/agentruntime/core/state_machine.py` | `tests/unit/test_workflow_models.py`, `tests/unit/test_workflow_validation.py`, `tests/unit/test_state_machine.py`, `tests/unit/test_execution_contracts.py` | PASS |
| R02 | Dependency-aware scheduling | 2 | `src/agentruntime/tools/registry.py`, `src/agentruntime/core/context.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/core/engine.py` | `tests/unit/test_engine_execution.py`, `examples/deterministic_data_pipeline.py` | PASS |
| R03 | Persistent execution state | 3 | `src/agentruntime/persistence/database.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/persistence/ownership.py`, `src/agentruntime/persistence/migrations/` | `tests/integration/test_sqlite_persistence.py`, `examples/deterministic_data_pipeline.py` | PASS |
| R04 | Atomic state and event persistence | 3 | `src/agentruntime/persistence/event_store.py`, `src/agentruntime/persistence/checkpoints.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/core/scheduler.py` | `tests/integration/test_sqlite_persistence.py` | PASS |
| R05 | Crash recovery | 4 | `src/agentruntime/core/reconstruction.py`, `src/agentruntime/reliability/recovery.py`, `src/agentruntime/reliability/reconciliation.py`, `src/agentruntime/persistence/migrations/v002_recovery.py`, `src/agentruntime/core/engine.py` | `tests/recovery/test_crash_recovery.py`, `examples/deterministic_data_pipeline.py` | PASS |
| R06 | Bounded retries | 5 | `src/agentruntime/reliability/errors.py`, `src/agentruntime/reliability/retry.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/persistence/migrations/v003_reliability.py`, `src/agentruntime/persistence/repositories.py` | `tests/integration/test_reliability_middleware.py`, `examples/reliability_demos.py` | PASS |
| R07 | Duplicate-effect prevention | 5 | `src/agentruntime/persistence/migrations/v003_reliability.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/core/engine.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/reliability/reconciliation.py` | `tests/integration/test_reliability_middleware.py`, `examples/reliability_demos.py` | PASS |
| R08 | Tool permissions | 6 | `src/agentruntime/security/policies.py`, `src/agentruntime/security/evaluator.py`, `src/agentruntime/security/filesystem.py`, `src/agentruntime/security/permissions.py`, `src/agentruntime/security/redaction.py`, `src/agentruntime/core/scheduler.py` | `tests/security/test_security_and_approvals.py`, `examples/security_demos.py` | PASS |
| R09 | Persistent approvals | 6 | `src/agentruntime/security/approvals.py`, `src/agentruntime/persistence/migrations/v004_security.py`, `src/agentruntime/persistence/repositories.py`, `src/agentruntime/core/engine.py`, `src/agentruntime/core/scheduler.py` | `tests/security/test_security_and_approvals.py`, `examples/security_demos.py` | PASS |
| R10 | Dynamic agent execution | 7 | `src/agentruntime/providers/`, `src/agentruntime/core/agent_loop.py`, `src/agentruntime/persistence/migrations/v005_agents.py`, `src/agentruntime/persistence/agent_repository.py`, `src/agentruntime/core/scheduler.py`, `src/agentruntime/core/engine.py`, `src/agentruntime/reliability/recovery.py` | `tests/integration/test_agent_execution.py`, `examples/agent_demos.py` | PASS |
| R11 | Runtime budgets | 7 | `src/agentruntime/reliability/budgets.py`, `src/agentruntime/persistence/migrations/v005_agents.py`, `src/agentruntime/persistence/agent_repository.py`, `src/agentruntime/core/agent_loop.py` | `tests/integration/test_agent_execution.py`, `examples/agent_demos.py` | PASS |
| R12 | MCP integration | 8 | `src/agentruntime/mcp/`, `src/agentruntime/persistence/migrations/v006_mcp.py`, `examples/mcp_fixture_server.py` | `tests/integration/test_mcp_integration.py`, `examples/mcp_demos.py` | PASS |
| R13 | Structured tracing | 9 | `src/agentruntime/observability/`, `src/agentruntime/persistence/migrations/v007_observability.py` | `tests/integration/test_observability_and_replay.py`, `examples/observability_demos.py` | PASS |
| R14 | Side-effect-free replay | 9 | `src/agentruntime/replay/` | `tests/integration/test_observability_and_replay.py`, `examples/observability_demos.py` | PASS |
| R15 | Developer interfaces (SDK/CLI/API) | 10 | Pending | Pending | NOT STARTED |
| R16 | Reference workflows | 11 | Pending | Pending | NOT STARTED |
| R17 | Fault injection | 12 | Pending | Pending | NOT STARTED |
| R18 | Reproducible benchmarks | 12 | Pending | Pending | NOT STARTED |
| R19 | Installable release | 13 | Pending | Pending | NOT STARTED |
