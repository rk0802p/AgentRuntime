# Benchmark Summary (Stage 12)

- Commit: `ee11a28d2901331ed34734aeb390e90899804373` (dirty: `True`)
- OS: `Windows-10-10.0.26300-SP0` | Python: `3.11.9`
- RAM: `7520.2 MB` total / `766.2 MB` available
- SQLite: `WAL + synchronous=FULL + foreign_keys=ON`
- RSS: `47.28 MB` initial -> `54.58 MB` peak main process
- Peak traced Python allocations (durable/OTel/CLI section): `612.6 KB`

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
