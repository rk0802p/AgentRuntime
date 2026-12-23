# Reference Workflow 3 — Customer Support Triage Agent

## 1. Problem
Automated customer support workflows must classify incoming tickets, look up authoritative policy guidance, draft structured replies, require human approval before contacting a customer, and avoid duplicate sends during crash recovery.

## 2. Why AgentRuntime Is Useful
AgentRuntime enforces explicit workflow tool scopes (`policy.lookup` only inside the agent), bounded budgets, persistent approvals surviving restart, cooperative idempotency against an isolated persistent outbox, conservative `UNKNOWN_OUTCOME` handling for ambiguous non-idempotent sends, and side-effect-free replay.

## 3. Architecture
```text
validate_ticket -> triage_agent (policy.lookup) -> validate_response
               -> send_simulated (approval required) -> record_outcome
```

## 4. Run Demo
```powershell
uv run python -m examples.support_triage.demo
```

## 5. Automated Verification
Covered by `tests/integration/test_stage11_reference_workflows.py` (`REF-008` through `REF-015`).

## 6. Known Limitations
- Default offline mode uses `MockModelProvider` with explicitly labeled `source: "scripted_fixture_triage"`.
- Simulated sends append to an isolated temporary JSONL fixture store (`SimulatedOutbox`); no real emails or messages are sent.
