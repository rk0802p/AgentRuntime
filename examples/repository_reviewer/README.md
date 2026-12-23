# Reference Workflow 1 — Repository Review Agent

## 1. Problem
Code review automation often needs to inspect repository files and diffs, run an AI analysis step, validate structured findings, and obtain human approval before writing a persistent report artifact.

## 2. Why AgentRuntime Is Useful
AgentRuntime enforces least-privilege filesystem and tool policies, persists every model decision and tool result, pauses execution safely while waiting for human approval (surviving restarts), and supports side-effect-free historical replay.

## 3. Architecture
```text
inspect_repo -> get_diff -> analyze_changes (agent) -> validate_review -> write_report (approval required)
```

## 4. Security Policy
`examples/repository_reviewer/handlers.py:build_security_policy()`:
- `repo.inspect`, `repo.get_diff`, `repo.read_file`, `repo.search`, `review.validate`: `ALLOW` (confined to fixture root via `FilesystemGuard`).
- `report.write`: `REQUIRE_APPROVAL` (confined to output dir).
- Everything else: default `DENY`.

## 5. Run Demo
```powershell
uv run python -m examples.repository_reviewer.demo
```

## 6. Automated Verification
Covered by `tests/integration/test_stage11_reference_workflows.py` (`REF-001`, `REF-002`, `REF-003`, `REF-014`).

## 7. Known Limitations
- Default offline mode uses `MockModelProvider` with explicitly labeled `source: "scripted_fixture_review"` output; it verifies runtime durability and policy enforcement, not live LLM code-review intelligence.
