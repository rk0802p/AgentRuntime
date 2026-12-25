# Final Benchmarks & Build Measurements — AgentRuntime & Studio

## 1. Environment & Provenance

- **OS:** `Windows-10-10.0.26300-SP0` (Windows 11)
- **CPU:** AMD Ryzen 5 5625U (6 cores / 12 logical threads, CPU-only, no discrete GPU)
- **RAM:** `7,520.2 MB` usable (~8 GB installed; limited free RAM during desktop use)
- **Python:** `3.11.9` | **Node.js:** `v24.23.0` | **npm:** `11.21.3`
- **SQLite settings:** `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON`
- **Note on provenance:** Runtime engine timings below are from the reproducible Stage 12 benchmark runner (`benchmarks/runner.py`, source commit `ee11a28`, raw artifacts under `benchmarks/results/`). Studio production bundle and build measurements were captured directly during **Stage 14D** on `main` (`208a50a` + Stage 14D polish).

## 2. Runtime Engine Benchmarks (Stage 12 Reference)

| Scenario | n | Median (ms) | p95 (ms) |
|---|---:|---:|---:|
| `inmemory_1_step` | 30 | `0.757` | `0.898` |
| `inmemory_5_step_linear` | 30 | `2.778` | `3.528` |
| `inmemory_20_step_linear` | 30 | `11.168` | `12.396` |
| `inmemory_20_step_parallel_c4` | 30 | `8.418` | `10.441` |
| `inmemory_100_step_linear` | 30 | `69.628` | `86.450` |
| `sqlite_5_step_telemetry_disabled` | 10 | `309.074` | n/a |
| `sqlite_5_step_telemetry_local_json` | 10 | `333.548` | n/a |
| `replay_5_step_full` | 20 | `27.881` | `45.366` |
| `cli_cold_inspect_subprocess` | 3 | `950.950` | n/a |

- **Main-process RSS (Stage 12 runner):** `47.28 MB` → `54.58 MB` peak; peak traced Python allocations: `612.6 KB`.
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
