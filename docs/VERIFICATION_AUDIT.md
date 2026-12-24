# Verification Audit (Stage 12)

Baseline commit audited: `ee11a28` (`402 passed in 100.19s`).

## Defects Discovered & Fixed in Stage 12

1. **`ProviderError` lost structured classification in `classify_exception()` (fixed):**
   - *Symptom:* `REF-009` had a weak assertion (`assert res.status in {SUCCEEDED, FAILED}`) masking that `ProviderError(..., category=TEMPORARY_SERVICE, retryable=True)` was falling through to non-retryable `HANDLER_FAILURE`.
   - *Root cause:* `ProviderError` inherited from `AgentRuntimeError` instead of `CategorizedError`. When `AgentLoopRunner` wrapped it in `HandlerExecutionError(...) from exc`, `classify_exception()` only checked `isinstance(cause, CategorizedError)`.
   - *Fix:* `ProviderError` now inherits from `CategorizedError` (`src/agentruntime/providers/base.py`), and `classify_exception()` honors `bool(target.retryable) and (cat in DEFAULT_RETRYABLE_CATEGORIES)` (`src/agentruntime/reliability/errors.py`).
   - *Safety preserved:* `AGENT` steps remain conservatively classified `SideEffectCategory.NON_IDEMPOTENT` at the step boundary, so a transient `ProviderError` fails closed without blindly re-dispatching the whole agent loop (`flaky.call_count == 1`). A `READ_ONLY` / `IDEMPOTENT` tool step properly retries and succeeds on attempt 2.
   - *Regression test:* `tests/integration/test_stage11_reference_workflows.py::test_ref_009_and_010_provider_failure_and_budget_exhaustion`.

## Honest Audit Findings on Earlier Claims

- **Data-quality grounding scope:** `examples/data_quality_agent/handlers.py::validate_report` checks **structured numerical claims** (`claimed_record_count`, `claimed_duplicate_count`). It does **not** verify arbitrary free-text claims inside `summary` or `prioritized_actions`.
- **`REF-003` vs. real subprocess kill:** `test_ref_003_persistent_review_approval_survives_restart` closes and reopens `Runtime` in-process. Real subprocess hard termination during `WAITING_APPROVAL` is now directly verified by `tests/recovery/test_stage12_fault_injection.py::test_stage12_real_subprocess_kill_during_approval_wait` (`os._exit(92)`).
- **`REF-012` vs. runtime-mediated idempotency:** `test_ref_012` tested `SimulatedOutbox` directly. Runtime-mediated cooperative idempotency across a real subprocess crash (`os._exit(93)`) is now directly verified by `test_stage12_cooperative_idempotency_after_crash_single_effect`.
- **Windows `DatabaseOwnerLock` kill-and-reacquire:** 10-iteration hard kill (`proc.kill(); proc.wait()`) probe in `test_stage12_windows_owner_lock_kill_and_reacquire_10_reps` passed `10/10` with zero stale lockouts. Fail-fast lock semantics remain unchanged.

## Verified Invariant Summary

| Invariant | Primary Verification | Status |
|-----------|---------------------|--------|
| Random DAG ordering, exact-once step execution, concurrency bound | `test_property_random_dag_respects_ordering_oracle_and_concurrency` | PASS |
| Cycles, self-deps, missing deps rejected | `test_property_cycle_always_rejected`, `test_property_self_dependency_always_rejected`, `test_property_missing_dependency_always_rejected` | PASS |
| Terminal states locked (run, step, approval) | `test_property_*_state_machine_*` | PASS |
| Canonical SHA-256 key-order invariance & mutation sensitivity | `test_property_canonical_hash_*` | PASS |
| Hard agent budgets never exceeded | `test_property_agent_hard_budgets_never_exceeded` | PASS |
| Repeated crash recovery (`n=5` real `os._exit(91)`) | `test_stage12_repeated_crash_recovery_5_reps` | PASS |
| Approval wait survives real `os._exit(92)` | `test_stage12_real_subprocess_kill_during_approval_wait` | PASS |
| Cooperative idempotency yields 1 external effect across `os._exit(93)` | `test_stage12_cooperative_idempotency_after_crash_single_effect` | PASS |
| Concurrent approval race has single winner | `test_stage12_concurrent_approval_decisions_single_winner` | PASS |
| Future schema migration rejected & replay triggers zero tripwires / no DB mutation | `test_stage12_future_schema_rejected_and_replay_tripwire` | PASS |
| Bounded concurrency stress (100-step linear + 24-step wide) | `test_stage12_bounded_concurrency_stress_wide_and_linear_dags` | PASS |
| DB integrity (`PRAGMA integrity_check`, FK check, monotonic sequences) | `_assert_db_invariants()` across recovery & stress tests | PASS |
