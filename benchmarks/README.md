# AgentRuntime Benchmarks

Reproducible local benchmark runner for Stage 12.

## Run

```powershell
uv run python benchmarks/runner.py
```

## Artifacts Generated

- `benchmarks/results/raw/benchmark_environment.json`
- `benchmarks/results/raw/benchmark_results.json`
- `benchmarks/results/raw/benchmark_results.csv`
- `benchmarks/results/summaries/benchmark_summary.md`

## Methodology Notes

- SQLite durability settings (`WAL` + `synchronous=FULL` + `foreign_keys=ON`) are never weakened.
- Warm lightweight workloads run `n=30` repetitions (reporting `p95`).
- Expensive cold-start/subprocess workloads run smaller explicitly labeled samples (`p95` omitted).
- Memory distinguishes main-process RSS (`psutil`) from traced Python heap allocations (`tracemalloc`).
- Do **not** compare these single-host local numbers directly against unrelated distributed systems.
