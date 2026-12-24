# Benchmarks (Stage 12)

Measured via `uv run python benchmarks/runner.py` on Windows 11 (`Windows-10-10.0.26300-SP0`), Python `3.11.9`, CPU-only (`7520.2 MB` total RAM / `766.2 MB` available), SQLite `WAL + synchronous=FULL + foreign_keys=ON`.

Raw artifacts:
- `benchmarks/results/raw/benchmark_environment.json`
- `benchmarks/results/raw/benchmark_results.json`
- `benchmarks/results/raw/benchmark_results.csv`
- `benchmarks/results/summaries/benchmark_summary.md`

## Summary Results

| Scenario | n | Min (ms) | Median (ms) | Mean (ms) | p95 (ms) | Max (ms) | Stdev (ms) |
|----------|---|----------|-------------|-----------|----------|----------|------------|
| `inmemory_1_step` | 30 | 0.708 | 0.757 | 0.782 | 0.898 | 0.971 | 0.062 |
| `inmemory_5_step_linear` | 30 | 2.635 | 2.778 | 2.929 | 3.528 | 3.758 | 0.298 |
| `inmemory_20_step_linear` | 30 | 10.672 | 11.168 | 11.306 | 12.396 | 12.695 | 0.470 |
| `inmemory_100_step_linear` | 30 | 67.296 | 69.628 | 71.031 | 86.450 | 88.079 | 4.802 |
| `inmemory_20_step_parallel_c4` | 30 | 7.220 | 8.418 | 8.745 | 10.441 | 18.639 | 1.973 |
| `sqlite_5_step_telemetry_disabled` | 10 | 285.100 | 309.074 | 309.024 | n/a | 346.106 | 20.143 |
| `replay_5_step_full` | 20 | 26.628 | 27.881 | 30.799 | 45.366 | 45.366 | 5.688 |
| `sqlite_5_step_telemetry_local_json` | 10 | 315.808 | 333.548 | 349.641 | n/a | 436.479 | 44.179 |
| `cli_cold_inspect_subprocess` | 3 | 910.022 | 950.950 | 982.850 | n/a | 1087.577 | 92.977 |

## Memory Observations

- Initial main-process RSS (`psutil`): `47.28 MB`
- Peak main-process RSS (`psutil`): `54.58 MB`
- Peak traced Python allocations (`tracemalloc`, durable/OTel/CLI section): `612.6 KB`

## Interpretation & Honest Caveats

- **Durability dominates latency:** 5-step in-memory median is `2.78 ms`, while durable SQLite (`WAL + synchronous=FULL`) is `309.07 ms` because every state transition, attempt, event, and checkpoint is fsynced durably.
- **Bounded parallelism helps:** 20-step parallel (`c=4`, `8.42 ms` median) outperforms 20-step linear (`11.17 ms` median).
- **Local telemetry overhead:** Local JSONL trace export added `~24.5 ms` (`~7.9%`) on the 5-step durable run.
- **Replay is cheap and side-effect-free:** `27.88 ms` median (`p95 45.37 ms`) with zero live model/tool calls.
- **CLI cold start:** `950.95 ms` median is dominated by Python interpreter + package startup.
- **No external framework claims:** These numbers measure AgentRuntime's own internal baselines only and make no speed claims versus Temporal, LangGraph, or other systems.
- **Working-tree note:** Measured with Stage 12 working tree changes on top of commit `ee11a28` (`dirty: True`).
