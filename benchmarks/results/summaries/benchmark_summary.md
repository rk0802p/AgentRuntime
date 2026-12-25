# Benchmark Summary (Stage 12)

- Commit: `1df7554b3800ced42dffc4584a4c4f77b156b4a6` (dirty: `False`)
- OS: `Windows-10-10.0.26300-SP0` | Python: `3.11.9`
- RAM: `7520.2 MB` total / `1201.2 MB` available
- SQLite: `WAL + synchronous=FULL + foreign_keys=ON`
- RSS: `46.98 MB` initial -> `54.38 MB` peak main process
- Peak traced Python allocations (durable/OTel/CLI section): `611.8 KB`

| Scenario | n | Min (ms) | Median (ms) | Mean (ms) | p95 (ms) | Max (ms) | Stdev (ms) |
|----------|---|----------|-------------|-----------|----------|----------|------------|
| `inmemory_1_step` | 30 | 0.701 | 0.778 | 0.829 | 1.126 | 1.172 | 0.135 |
| `inmemory_5_step_linear` | 30 | 2.673 | 2.953 | 3.068 | 3.639 | 3.641 | 0.312 |
| `inmemory_20_step_linear` | 30 | 10.535 | 11.755 | 11.847 | 13.314 | 14.329 | 0.812 |
| `inmemory_100_step_linear` | 30 | 63.877 | 74.735 | 77.781 | 89.261 | 96.386 | 7.886 |
| `inmemory_20_step_parallel_c4` | 30 | 7.119 | 9.652 | 9.751 | 11.931 | 18.405 | 1.991 |
| `sqlite_5_step_telemetry_disabled` | 10 | 323.025 | 344.780 | 376.301 | n/a | 465.723 | 56.512 |
| `replay_5_step_full` | 20 | 24.075 | 24.474 | 24.775 | 26.234 | 26.234 | 0.691 |
| `sqlite_5_step_telemetry_local_json` | 10 | 333.333 | 395.902 | 387.034 | n/a | 464.044 | 44.789 |
| `cli_cold_inspect_subprocess` | 3 | 776.575 | 787.775 | 791.406 | n/a | 809.869 | 16.941 |
