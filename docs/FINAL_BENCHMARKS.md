# Final Benchmarks & Build Measurements — AgentRuntime & Studio

## 1. Environment & Provenance

- **Exact measured commit:** `1df7554b3800ced42dffc4584a4c4f77b156b4a6` (**`dirty: False`**)
- **OS:** `Windows-10-10.0.26300-SP0` (Windows 11)
- **CPU:** AMD Ryzen 5 5625U (6 cores / 12 logical threads, CPU-only, no discrete GPU)
- **RAM:** `7,520.2 MB` total / `1,201.2 MB` available during benchmark run
- **Python:** `3.11.9` | **Node.js:** `v24.23.0` | **npm:** `11.21.3`
- **SQLite settings:** `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`
- **Raw artifacts:** `benchmarks/results/raw/` and `benchmarks/results/summaries/benchmark_summary.md`

## 2. Runtime Engine Benchmarks (Clean Commit `1df7554`, `dirty: False`)

| Scenario | n | Min (ms) | Median (ms) | Mean (ms) | p95 (ms) | Max (ms) | Stdev (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `inmemory_1_step` | 30 | `0.701` | `0.778` | `0.829` | `1.126` | `1.172` | `0.135` |
| `inmemory_5_step_linear` | 30 | `2.673` | `2.953` | `3.068` | `3.639` | `3.641` | `0.312` |
| `inmemory_20_step_linear` | 30 | `10.535` | `11.755` | `11.847` | `13.314` | `14.329` | `0.812` |
| `inmemory_100_step_linear` | 30 | `63.877` | `74.735` | `77.781` | `89.261` | `96.386` | `7.886` |
| `inmemory_20_step_parallel_c4` | 30 | `7.119` | `9.652` | `9.751` | `11.931` | `18.405` | `1.991` |
| `sqlite_5_step_telemetry_disabled` | 10 | `323.025` | `344.780` | `376.301` | n/a | `465.723` | `56.512` |
| `sqlite_5_step_telemetry_local_json` | 10 | `333.333` | `395.902` | `387.034` | n/a | `464.044` | `44.789` |
| `replay_5_step_full` | 20 | `24.075` | `24.474` | `24.775` | `26.234` | `26.234` | `0.691` |
| `cli_cold_inspect_subprocess` | 3 | `776.575` | `787.775` | `791.406` | n/a | `809.869` | `16.941` |

- **Main-process RSS:** `46.98 MB` initial → `54.38 MB` peak; peak traced Python allocations: `611.8 KB`.
- **Live demo HTTP operational timings (`scripts/run_demo.py`, single sample):**
  - `POST /api/v1/runs/{id}/replay` (`full_structured`): `17.46 ms`
  - `POST /api/v1/runs` (`202 Accepted`, `execute_now=False`): `32.99 ms`
  - `POST /api/v1/approvals/{id}/decision` (`approve`): `38.01 ms`
  - `POST /api/v1/runs/{id}/resume` (approved run to `succeeded`): `436.19 ms`
- **Separate Stage 8 MCP benchmark** (`n=10`, `mcp==2.4.0` local `stdio` fixture): warm `echo` invocation median `3.29 ms` (startup + handshake `1,538.14 ms`, combined parent+child RSS `157.24 MB`). See [BENCHMARKS.md](BENCHMARKS.md).

## 3. Studio Production Bundle Measurements (Stage 14D)

Captured from `cd studio && npm run build` (`vite v8.4.6`, **built in `816ms`**):

| Asset | Uncompressed | Gzip | Loading |
|---|---:|---:|---|
| `dist/index.html` | `0.47 kB` | `0.31 kB` | Initial |
| `dist/assets/index-k7e-zV8D.css` | `29.94 kB` | `6.38 kB` | Initial |
| `dist/assets/index--xoNspbX.js` | `379.69 kB` | `112.78 kB` | Initial |
| `dist/assets/ConfirmDialog-DYnJS_0w.js` | `2.03 kB` | `0.95 kB` | Lazy |
| `dist/assets/ToolsPage-wzMHN5EG.js` | `4.32 kB` | `1.53 kB` | Lazy |
| `dist/assets/SafeJsonInspector-BX0wTChp.js` | `7.85 kB` | `2.35 kB` | Lazy |
| `dist/assets/ApprovalsPage-Bojnyi_G.js` | `12.47 kB` | `3.84 kB` | Lazy |
| `dist/assets/WorkflowDetailPage-C5arvIwJ.js` | `18.10 kB` | `5.09 kB` | Lazy |
| `dist/assets/RunInspectorPage-BEUGFD3D.js` | `50.57 kB` | `12.81 kB` | Lazy |
| `dist/assets/WorkflowDagCanvas-CNXJE8HP.js` | `259.56 kB` | `88.54 kB` | Lazy |
| `dist/assets/WorkflowDagCanvas-BNjmgm1_.css` | `16.03 kB` | `2.71 kB` | Lazy |

- **Python package artifact sizes (`uv build`):**
  - `dist/agentruntime-0.1.0-py3-none-any.whl`: `216,434` bytes (~`211 KB`)
  - `dist/agentruntime-0.1.0.tar.gz`: `616,272` bytes (~`602 KB`)

## 4. Test Execution Timing

- Backend offline suite (`425 passed`): `141.85s`
- Studio unit/component suite (`48 passed`, 8 files): `3.68s`

## 5. Honest Limitations

- All benchmarks are single-machine measurements on one CPU-only Windows 11 laptop; they do **not** predict multi-node, cloud, or production database throughput.
- Runtime RSS does not include browser, Node/Vite preview, or optional MCP subprocess memory.
- Stage 14D did not re-run the Stage 12 `benchmarks/runner.py` script because zero core engine runtime code was changed in Stage 14D.
