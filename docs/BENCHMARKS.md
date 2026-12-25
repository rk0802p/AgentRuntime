# Benchmarks & Build Measurements

This is the single authoritative benchmark document for **AgentRuntime** and **AgentRuntime Studio**. All measurements were collected on modest CPU-only local hardware and make **no** speed claims against external frameworks (such as Temporal or LangGraph).

---

## 1. Final Clean-Commit Runtime Benchmarks (`1df7554`, `dirty: False`)

### Environment & Provenance

- **Exact measured commit:** `1df7554b3800ced42dffc4584a4c4f77b156b4a6` (**`dirty: False`** — pre-sanitization local checkpoint)
- **OS:** `Windows-10-10.0.26300-SP0` (Windows 11)
- **CPU:** AMD Ryzen 5 5625U (6 cores / 12 logical threads, CPU-only, no discrete GPU)
- **RAM:** `7,520.2 MB` total / `1,201.2 MB` available during benchmark run
- **Python:** `3.11.9` | **Node.js:** `v24.23.0` | **npm:** `11.21.3`
- **SQLite settings:** `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`
- **Command:** `uv run python benchmarks/runner.py`
- **Raw artifacts:** `benchmarks/results/raw/` and `benchmarks/results/summaries/benchmark_summary.md`

### Latency Results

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

- **Main-process RSS (`psutil`):** `46.98 MB` initial → `54.38 MB` peak.
- **Peak traced Python allocations (`tracemalloc`):** `611.8 KB`.

### Live Demo HTTP Operational Timings (`scripts/run_demo.py`, single sample)

- `POST /api/v1/runs/{id}/replay` (`full_structured`): `17.46 ms`
- `POST /api/v1/runs` (`202 Accepted`, `execute_now=False`): `32.99 ms`
- `POST /api/v1/approvals/{id}/decision` (`approve`): `38.01 ms`
- `POST /api/v1/runs/{id}/resume` (approved run to `succeeded`): `436.19 ms`

---

## 2. Historical Stage 12 Runtime Baseline (`ee11a28`, `dirty: True`)

Kept for provenance — these earlier Stage 12 measurements were collected with uncommitted Stage 12 working-tree changes on top of commit `ee11a28` (`dirty: True`).

- **Environment:** `Windows-10-10.0.26300-SP0`, Python `3.11.9`, CPU-only (`7,520.2 MB` total RAM / `766.2 MB` available), SQLite `WAL + synchronous=FULL + foreign_keys=ON`.

| Scenario | n | Min (ms) | Median (ms) | Mean (ms) | p95 (ms) | Max (ms) | Stdev (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `inmemory_1_step` | 30 | `0.708` | `0.757` | `0.782` | `0.898` | `0.971` | `0.062` |
| `inmemory_5_step_linear` | 30 | `2.635` | `2.778` | `2.929` | `3.528` | `3.758` | `0.298` |
| `inmemory_20_step_linear` | 30 | `10.672` | `11.168` | `11.306` | `12.396` | `12.695` | `0.470` |
| `inmemory_100_step_linear` | 30 | `67.296` | `69.628` | `71.031` | `86.450` | `88.079` | `4.802` |
| `inmemory_20_step_parallel_c4` | 30 | `7.220` | `8.418` | `8.745` | `10.441` | `18.639` | `1.973` |
| `sqlite_5_step_telemetry_disabled` | 10 | `285.100` | `309.074` | `309.024` | n/a | `346.106` | `20.143` |
| `sqlite_5_step_telemetry_local_json` | 10 | `315.808` | `333.548` | `349.641` | n/a | `436.479` | `44.179` |
| `replay_5_step_full` | 20 | `26.628` | `27.881` | `30.799` | `45.366` | `45.366` | `5.688` |
| `cli_cold_inspect_subprocess` | 3 | `910.022` | `950.950` | `982.850` | n/a | `1,087.577` | `92.977` |

- **Main-process RSS (`psutil`):** `47.28 MB` initial → `54.58 MB` peak.
- **Peak traced Python allocations (`tracemalloc`):** `612.6 KB`.

---

## 3. Stage 8 MCP Integration Benchmark (`stdio` Subprocess)

Measured during Stage 8 on Windows 11, Python `3.11.9`, `mcp==2.4.0`, protocol `2026-07-28`, `examples/mcp_fixture_server.py` local `stdio` subprocess (`n=10`):

- **Subprocess startup + protocol handshake:** `1,538.14 ms`
- **Initial discovery (9 tools + schema validation + fingerprinting):** `18.16 ms`
- **Warm tool invocation (`echo`, `n=10`):** median `3.29 ms` (min `2.30 ms`, max `6.83 ms`)
- **Demo A engine execution (end-to-end with SQLite + policy audit):** `92.37 ms` (connect `1,434.07 ms`, discovery `15.81 ms`)
- **Combined `psutil` process-tree RSS (parent + MCP fixture child tree):** `157.24 MB` (`parent=76.85 MB`, `children=80.39 MB`)

---

## 4. AgentRuntime Studio Production Bundle & Build Measurements (Stage 14D)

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

- **Python package artifact sizes (`uv build` at Stage 14D):**
  - `dist/agentruntime-0.1.0-py3-none-any.whl`: `216,434` bytes (~`211 KB`)
  - `dist/agentruntime-0.1.0.tar.gz`: `616,272` bytes (~`602 KB`)
- **Test execution timing (Stage 14D):**
  - Backend offline suite (`425 passed`): `141.85s`
  - Studio unit/component suite (`48 passed`, 8 files): `3.68s`

---

## 5. Interpretation & Limitations

- **Durability dominates latency:** In-memory 5-step execution takes `< 3 ms`, while durable SQLite (`WAL + synchronous=FULL`) takes `~309–345 ms` because every state transition, attempt, event, and checkpoint is committed durably.
- **Bounded parallelism helps:** 20-step parallel (`c=4`) consistently outperforms 20-step linear execution.
- **Replay is cheap and side-effect-free:** `~24–28 ms` median for full 5-step structured replay with zero live model or tool calls.
- **CLI cold start:** `~788–951 ms` median is dominated by Python interpreter and package startup.
- **Single-machine scope:** All measurements come from one CPU-only Windows 11 laptop and do **not** predict multi-node, cloud, or production database throughput. Runtime RSS does not include browser, Node/Vite preview, or optional MCP subprocess memory.
