# AgentRuntime Studio — Workflow Visualization (Stage 14B)

## Architecture

Workflow DAG visualization converts the immutable canonical `WorkflowDefinition` returned by `GET /api/v1/workflows/{workflow_version_id}` into React Flow nodes and edges through a pure, independently testable module:

- **`studio/src/features/workflows/graph/workflowGraph.ts`** — Pure graph construction, validation, deterministic layered layout (`computeLayeredLayout`), and runtime status overlay (`applyStepStatusOverlay`).
- **`studio/src/features/workflows/graph/StepNode.tsx`** — Custom React Flow node distinguishing step categories (`function`, `tool`, `agent`, or unknown) using icons, text labels, and semantic borders.
- **`studio/src/features/workflows/graph/WorkflowDagCanvas.tsx`** — Read-only `@xyflow/react` canvas with pan/zoom/fit-view controls, optional minimap (`>= 6` nodes), scheduling vs data-ref edge toggle, and a keyboard-accessible step navigator matching topological order.

## Deterministic Layered Layout

Instead of adding a third-party layout engine (`dagre` or `elkjs`), Studio implements a compact deterministic layered layout:

1. **Cycle detection & topological ordering** via Kahn's algorithm with lexicographical tie-breaking.
2. **Longest-path rank assignment** (`rank = 0` for root steps, `max(parentRank + 1)` for dependents).
3. **Intra-rank barycenter ordering** averaged over parent row indices, with step ID tie-breaking.
4. **Fixed coordinates** (`DAG_NODE_WIDTH = 248`, `DAG_NODE_HEIGHT = 96`, `DAG_RANK_GAP = 84`, `DAG_ROW_GAP = 36`).

The same workflow definition always produces identical node coordinates regardless of input array ordering. Layout rank represents dependency depth, **not** guaranteed runtime execution order.

## Edge Semantics

- **Scheduling dependencies (`depends_on`):** solid gray smoothstep edges (`id = "dep:<source>-><target>"`).
- **Data references (`input_refs`):** optional toggle rendering dashed indigo edges (`id = "ref:<source>-><target>:<inputKey>"`).

Data references are kept visually distinct from scheduling dependencies and are never synthesized artificially.

## Runtime Status Overlays & Version Pinning

- `applyStepStatusOverlay()` injects persisted `StepSummaryResponse` records **without recomputing node positions**, preserving viewport zoom/pan and selection across polling intervals.
- In `RunInspectorPage`, the graph always fetches the **exact historical `workflow_version_id`** persisted on the run and verifies `run.workflow_hash === workflow.definition_hash`. If the historical definition is missing or mismatched, the graph is disabled rather than substituting a newer workflow version.

## Validation & Performance Notes

- Reports duplicate step IDs, missing dependencies, cycles, and unrecognized step types without silently repairing malformed definitions.
- `WorkflowDetailPage` and `RunInspectorPage` are lazy-loaded via `React.lazy` so Stage 14A's initial bundle remains small.
- Tested with unit tests on single-node, linear, diamond, multi-root, cycle, and malformed graphs.
