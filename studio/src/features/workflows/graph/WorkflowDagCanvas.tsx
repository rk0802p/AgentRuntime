import { useMemo, useState } from "react";
import {
  Background,
  Controls,
  MarkerType,
  MiniMap,
  ReactFlow,
  type Edge,
  type Node,
  type NodeTypes,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { AlertTriangle } from "lucide-react";
import type { StepSummaryResponse, WorkflowDefinitionSchema } from "@/types/api";
import { getStepStatusMeta } from "@/lib/formatting/format";
import { StepNode } from "./StepNode";
import { applyStepStatusOverlay, buildWorkflowGraph } from "./workflowGraph";

const NODE_TYPES: NodeTypes = {
  stepNode: StepNode,
};

interface WorkflowDagCanvasProps {
  definition: WorkflowDefinitionSchema;
  runtimeSteps?: StepSummaryResponse[] | null;
  selectedStepId: string | null;
  highlightedStepId?: string | null;
  onSelectStep: (stepId: string | null) => void;
  heightClass?: string;
}

export function WorkflowDagCanvas({
  definition,
  runtimeSteps = null,
  selectedStepId,
  highlightedStepId = null,
  onSelectStep,
  heightClass = "h-[400px]",
}: WorkflowDagCanvasProps) {
  const [showDataRefs, setShowDataRefs] = useState(false);

  // Recompute canonical layout ONLY when the immutable definition changes.
  const baseGraph = useMemo(() => buildWorkflowGraph(definition), [definition]);

  // Overlay persisted runtime state without recalculating node positions.
  const positionedNodes = useMemo(
    () =>
      applyStepStatusOverlay(baseGraph.nodes, runtimeSteps, {
        selectedStepId,
        highlightedStepId,
      }),
    [baseGraph.nodes, highlightedStepId, runtimeSteps, selectedStepId],
  );

  const flowNodes: Node[] = useMemo(
    () =>
      positionedNodes.map((n) => ({
        id: n.id,
        type: "stepNode",
        position: n.position,
        data: n.data,
        draggable: false,
        selectable: true,
      })),
    [positionedNodes],
  );

  const flowEdges: Edge[] = useMemo(() => {
    const depEdges: Edge[] = baseGraph.dependencyEdges.map((edge) => ({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      type: "smoothstep",
      markerEnd: { type: MarkerType.ArrowClosed, color: "#6b7280", width: 16, height: 16 },
      style: { stroke: "#6b7280", strokeWidth: 1.5 },
      label: edge.label,
      labelStyle: { fontSize: 10, fill: "#4b5563", fontFamily: "var(--font-mono)" },
      labelBgStyle: { fill: "#ffffff", fillOpacity: 0.9 },
    }));

    if (!showDataRefs) {
      return depEdges;
    }

    const refEdges: Edge[] = baseGraph.dataRefEdges.map((edge) => ({
      id: edge.id,
      source: edge.source,
      target: edge.target,
      type: "smoothstep",
      markerEnd: { type: MarkerType.ArrowClosed, color: "#4f46e5", width: 14, height: 14 },
      style: { stroke: "#4f46e5", strokeWidth: 1.25, strokeDasharray: "5 4" },
      label: edge.label,
      labelStyle: { fontSize: 10, fill: "#4338ca", fontFamily: "var(--font-mono)" },
      labelBgStyle: { fill: "#eef2ff", fillOpacity: 0.92 },
    }));

    return [...depEdges, ...refEdges];
  }, [baseGraph.dataRefEdges, baseGraph.dependencyEdges, showDataRefs]);

  const hasDataRefs = baseGraph.dataRefEdges.length > 0;

  return (
    <div className="space-y-2.5">
      {baseGraph.issues.length > 0 ? (
        <div
          role="alert"
          className="rounded-[var(--radius-md)] border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-3.5 py-2.5 text-xs text-[var(--status-warning-fg)]"
        >
          <div className="flex items-center gap-1.5 font-medium">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>Graph validation warnings ({baseGraph.issues.length})</span>
          </div>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {baseGraph.issues.map((issue, idx) => (
              <li key={`${issue.kind}-${issue.stepId}-${idx}`}>{issue.message}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-secondary)]">
        <div className="flex flex-wrap items-center gap-3">
          <span>
            <strong className="font-mono text-[var(--text-primary)]">
              {baseGraph.nodes.length}
            </strong>{" "}
            step{baseGraph.nodes.length === 1 ? "" : "s"}
          </span>
          <span>
            <strong className="font-mono text-[var(--text-primary)]">
              {baseGraph.dependencyEdges.length}
            </strong>{" "}
            scheduling {baseGraph.dependencyEdges.length === 1 ? "dependency" : "dependencies"}
          </span>
          {hasDataRefs ? (
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-[var(--text-secondary)]">
              <input
                type="checkbox"
                checked={showDataRefs}
                onChange={(e) => setShowDataRefs(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-[var(--border-strong)] accent-[var(--accent)]"
              />
              <span>Show data refs ({baseGraph.dataRefEdges.length})</span>
            </label>
          ) : null}
        </div>
        <span className="text-[11px] text-[var(--text-muted)]">
          Layout order reflects dependency rank, not guaranteed runtime schedule
        </span>
      </div>

      <div
        className={`overflow-hidden rounded-[var(--radius-lg)] border border-[var(--border-subtle)] bg-[var(--bg-surface)] ${heightClass}`}
      >
        <ReactFlow
          nodes={flowNodes}
          edges={flowEdges}
          nodeTypes={NODE_TYPES}
          fitView
          fitViewOptions={{ padding: 0.2 }}
          nodesDraggable={false}
          nodesConnectable={false}
          deleteKeyCode={null}
          minZoom={0.25}
          maxZoom={1.75}
          onNodeClick={(_event, node) => onSelectStep(node.id)}
          onPaneClick={() => onSelectStep(null)}
          proOptions={{ hideAttribution: true }}
        >
          <Background gap={20} size={1} color="#e5e7eb" />
          <Controls showInteractive={false} />
          {baseGraph.nodes.length >= 6 ? <MiniMap zoomable pannable nodeStrokeWidth={2} /> : null}
        </ReactFlow>
      </div>

      {/* Keyboard-accessible step navigator matching canonical topological order */}
      <div role="group" aria-label="Step navigator" className="flex flex-wrap items-center gap-1.5">
        <span className="mr-1 text-[11px] font-medium text-[var(--text-muted)]">Steps:</span>
        {baseGraph.topologicalOrder.map((stepId) => {
          const isActive = selectedStepId === stepId;
          const runtime = runtimeSteps?.find((s) => s.step_id === stepId);
          const meta = runtime ? getStepStatusMeta(runtime.status) : null;
          return (
            <button
              key={stepId}
              type="button"
              onClick={() => onSelectStep(isActive ? null : stepId)}
              aria-pressed={isActive}
              className={`inline-flex items-center gap-1.5 rounded-[var(--radius-sm)] border px-2 py-1 font-mono text-[11px] transition-colors ${
                isActive
                  ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"
                  : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--text-primary)]"
              }`}
            >
              <span>{stepId}</span>
              {meta ? (
                <span className="font-sans text-[10px] opacity-80">· {meta.label}</span>
              ) : null}
            </button>
          );
        })}
      </div>
    </div>
  );
}
