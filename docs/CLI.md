# Command-Line Interface (`agentruntime`)

The CLI uses Typer and Rich (optional `cli` extra) and delegates all business logic to the shared `ApplicationService`.

## Installation

```powershell
uv sync --locked --extra cli
# or
pip install "agentruntime[cli]"
```

## Command Reference

### Setup & Diagnostics
- `agentruntime --version`
- `agentruntime --help`
- `agentruntime init --db PATH [--json]`
- `agentruntime doctor --db PATH [--json]`
- `agentruntime db check --db PATH [--json]`
- `agentruntime db backup DESTINATION --db PATH [--json]`
- `agentruntime db restore BACKUP_FILE --db PATH [--force] [--json]`
- `agentruntime db prune --db PATH [--older-than-days 30] [--apply] [--json]`

### Workflows
- `agentruntime workflow validate WORKFLOW.json [--json]`
- `agentruntime workflow register WORKFLOW.json --db PATH [--json]`
- `agentruntime workflow list --db PATH [--limit N] [--json]`
- `agentruntime workflow inspect WORKFLOW_ID --db PATH [--json]`

### Executions
- `agentruntime run start WORKFLOW.json --db PATH [--inputs '{}'] [--idempotency-key KEY] [--json]`
- `agentruntime run list --db PATH [--status STATUS] [--limit N] [--json]`
- `agentruntime run inspect RUN_ID --db PATH [--json]`
- `agentruntime run resume RUN_ID --db PATH [--json]`
- `agentruntime run cancel RUN_ID --db PATH [--reason TEXT] [--json]`

### Approvals (Trusted Operator)
- `agentruntime approval list --db PATH [--run-id ID] [--json]`
- `agentruntime approval inspect APPROVAL_ID --db PATH [--json]`
- `agentruntime approval approve APPROVAL_ID --actor OPERATOR_ID --db PATH [--note TEXT] [--yes] [--json]`
- `agentruntime approval reject APPROVAL_ID --actor OPERATOR_ID --db PATH [--note TEXT] [--yes] [--json]`

Non-interactive `--json` approval/rejection requires explicit `--yes` confirmation.

### Observability & Replay
- `agentruntime events list RUN_ID --db PATH [--from-seq N] [--limit N] [--json]`
- `agentruntime trace export RUN_ID --db PATH [--json]`
- `agentruntime metrics show --db PATH [--json]`
- `agentruntime replay RUN_ID --db PATH [--mode metadata_only|full_structured] [--json]`

### Local REST API & Studio
- `agentruntime serve --db PATH [--host 127.0.0.1] [--port 8000]`
- `agentruntime studio --db PATH [--host 127.0.0.1] [--port 8000] [--dist-dir PATH]`

`agentruntime studio` serves the REST API and prebuilt Studio SPA from one loopback origin, auto-discovering the optional `agentruntime-studio` wheel when installed or falling back to `studio/dist` (or `--dist-dir`).

Requires at least one configured token env var (minimum 16 characters):
- `AGENTRUNTIME_OPERATOR_TOKEN`
- `AGENTRUNTIME_EXECUTOR_TOKEN`
- `AGENTRUNTIME_READER_TOKEN`

## JSON Output Contract

When `--json` is passed:
- Strictly machine-readable JSON is written to **stdout**.
- Diagnostics and errors are written to **stderr**.
- No ANSI/Rich formatting is mixed into JSON output.

## Exit Codes

| Code | Meaning |
|------|---------|
| `0` | Success |
| `2` | Invalid command or configuration |
| `3` | Workflow validation failure |
| `4` | Execution failure |
| `5` | Permission or approval denial |
| `6` | Resource not found |
| `7` | Database ownership conflict |
| `8` | Runtime unavailable / missing optional extra |
