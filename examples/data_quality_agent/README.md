# Reference Workflow 2 — Data Quality and Validation Agent

## 1. Problem
Data pipelines should never rely on an LLM to compute statistics directly. Instead, deterministic code should compute exact validation metrics in parallel, and a bounded AI step should explain and prioritize remediation.

## 2. Why AgentRuntime Is Useful
AgentRuntime executes the four independent checks (`validate_schema`, `detect_missing`, `detect_duplicates`, `compute_stats`) concurrently with bounded concurrency, preserves successful branch outputs on failure, persists checkpoints for crash recovery, and enforces grounding validation on model output.

## 3. Architecture
```text
load_csv -> [validate_schema | detect_missing | detect_duplicates | compute_stats]
         -> merge_findings -> explain_findings (agent) -> validate_report
```

## 4. Golden Outputs
`fixtures/golden_outputs.json` contains independently prepared expected counts and statistics for `clean.csv` and `dirty.csv`.

## 5. Run Demo
```powershell
uv run python -m examples.data_quality_agent.demo
```

## 6. Automated Verification
Covered by `tests/integration/test_stage11_reference_workflows.py` (`REF-004`, `REF-005`, `REF-006`, `REF-007`).

## 7. Known Limitations
- Default offline mode uses `MockModelProvider` with explicitly labeled `source: "scripted_fixture_explanation"`.
