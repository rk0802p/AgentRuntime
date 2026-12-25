import type {
  StepDefinitionSchema,
  StepSummaryResponse,
  WorkflowDefinitionSchema,
} from "@/types/api";

export const DAG_NODE_WIDTH = 248;
export const DAG_NODE_HEIGHT = 96;
export const DAG_RANK_GAP = 84;
export const DAG_ROW_GAP = 36;

export const KNOWN_STEP_TYPES = new Set(["function", "tool", "agent"]);

export interface GraphValidationIssue {
  kind: "duplicate_step_id" | "missing_dependency" | "cycle_detected" | "unknown_step_type";
  stepId: string;
  message: string;
}

export interface WorkflowNodeData extends Record<string, unknown> {
  step: StepDefinitionSchema;
  runtimeStep: StepSummaryResponse | null;
  hasRuntimeOverlay: boolean;
  isSelected: boolean;
  isHighlighted: boolean;
  isUnknownType: boolean;
  hasRetryPolicy: boolean;
  requiresApproval: boolean;
  isAllSettledJoin: boolean;
  dependencyCount: number;
  inputRefCount: number;
}

export interface PositionedNode {
  id: string;
  position: { x: number; y: number };
  data: WorkflowNodeData;
}

export interface GraphEdgeRecord {
  id: string;
  source: string;
  target: string;
  edgeKind: "dependency" | "data_ref";
  isConditional?: boolean;
  label?: string;
}

function formatBranchConditionLabel(when: {
  output_key: string;
  operator: string;
  value?: unknown;
}): string {
  if (when.operator === "truthy") return `when ${when.output_key}`;
  if (when.operator === "falsy") return `when !${when.output_key}`;
  const rendered = JSON.stringify(when.value);
  return `when ${when.output_key} ${when.operator} ${rendered}`;
}

export interface WorkflowGraphResult {
  nodes: PositionedNode[];
  dependencyEdges: GraphEdgeRecord[];
  dataRefEdges: GraphEdgeRecord[];
  topologicalOrder: string[];
  issues: GraphValidationIssue[];
  ranks: Record<string, number>;
}

export interface LayoutResult {
  positions: Record<string, { x: number; y: number }>;
  ranks: Record<string, number>;
  topologicalOrder: string[];
  hasCycle: boolean;
}

/**
 * Pure deterministic layered DAG layout using Kahn's algorithm with
 * longest-path rank assignment and barycenter intra-rank ordering.
 *
 * Guarantees identical output coordinates for identical workflow definitions
 * regardless of input array order. Never invents edges.
 */
export function computeLayeredLayout(
  stepIds: string[],
  dependencyMap: Map<string, string[]>,
): LayoutResult {
  const uniqueIds = Array.from(new Set(stepIds)).sort((a, b) => a.localeCompare(b));
  const idSet = new Set(uniqueIds);

  const inDegree = new Map<string, number>();
  const children = new Map<string, string[]>();
  const validParents = new Map<string, string[]>();

  for (const id of uniqueIds) {
    inDegree.set(id, 0);
    children.set(id, []);
    validParents.set(id, []);
  }

  for (const id of uniqueIds) {
    const parents = (dependencyMap.get(id) ?? []).filter((p) => idSet.has(p) && p !== id);
    const dedupedParents = Array.from(new Set(parents)).sort((a, b) => a.localeCompare(b));
    validParents.set(id, dedupedParents);
    inDegree.set(id, dedupedParents.length);
    for (const parent of dedupedParents) {
      children.get(parent)?.push(id);
    }
  }

  for (const list of children.values()) {
    list.sort((a, b) => a.localeCompare(b));
  }

  // Kahn's algorithm with deterministic lexicographical tie-breaking.
  const ready: string[] = uniqueIds.filter((id) => (inDegree.get(id) ?? 0) === 0);
  const topologicalOrder: string[] = [];
  const rankMap = new Map<string, number>();

  for (const root of ready) {
    rankMap.set(root, 0);
  }

  while (ready.length > 0) {
    ready.sort((a, b) => a.localeCompare(b));
    const current = ready.shift();
    if (!current) break;
    topologicalOrder.push(current);

    const currentRank = rankMap.get(current) ?? 0;
    for (const child of children.get(current) ?? []) {
      const prevRank = rankMap.get(child) ?? 0;
      if (currentRank + 1 > prevRank) {
        rankMap.set(child, currentRank + 1);
      }
      const nextDegree = (inDegree.get(child) ?? 0) - 1;
      inDegree.set(child, nextDegree);
      if (nextDegree === 0) {
        ready.push(child);
      }
    }
  }

  const hasCycle = topologicalOrder.length < uniqueIds.length;
  if (hasCycle) {
    const placed = new Set(topologicalOrder);
    const remaining = uniqueIds.filter((id) => !placed.has(id));
    for (const id of remaining) {
      if (!rankMap.has(id)) {
        rankMap.set(id, 0);
      }
      topologicalOrder.push(id);
    }
  }

  // Group nodes by rank.
  const layers = new Map<number, string[]>();
  for (const id of uniqueIds) {
    const rank = rankMap.get(id) ?? 0;
    const bucket = layers.get(rank);
    if (bucket) {
      bucket.push(id);
    } else {
      layers.set(rank, [id]);
    }
  }

  const sortedRanks = Array.from(layers.keys()).sort((a, b) => a - b);
  const rowIndexMap = new Map<string, number>();

  // Assign deterministic intra-rank order using parent barycenter with ID tie-break.
  for (const rank of sortedRanks) {
    const bucket = layers.get(rank) ?? [];
    bucket.sort((a, b) => {
      const pa = validParents.get(a) ?? [];
      const pb = validParents.get(b) ?? [];
      if (pa.length > 0 && pb.length > 0) {
        const avgA = pa.reduce((acc, p) => acc + (rowIndexMap.get(p) ?? 0), 0) / pa.length;
        const avgB = pb.reduce((acc, p) => acc + (rowIndexMap.get(p) ?? 0), 0) / pb.length;
        if (avgA !== avgB) {
          return avgA - avgB;
        }
      }
      return a.localeCompare(b);
    });
    bucket.forEach((id, idx) => rowIndexMap.set(id, idx));
  }

  const maxLayerSize = Math.max(1, ...sortedRanks.map((r) => (layers.get(r) ?? []).length));
  const totalHeight = maxLayerSize * DAG_NODE_HEIGHT + (maxLayerSize - 1) * DAG_ROW_GAP;

  const positions: Record<string, { x: number; y: number }> = {};
  const ranks: Record<string, number> = {};

  for (const rank of sortedRanks) {
    const bucket = layers.get(rank) ?? [];
    const layerHeight = bucket.length * DAG_NODE_HEIGHT + (bucket.length - 1) * DAG_ROW_GAP;
    const yOffset = Math.max(0, (totalHeight - layerHeight) / 2);

    bucket.forEach((id, rowIdx) => {
      positions[id] = {
        x: rank * (DAG_NODE_WIDTH + DAG_RANK_GAP),
        y: Math.round(yOffset + rowIdx * (DAG_NODE_HEIGHT + DAG_ROW_GAP)),
      };
      ranks[id] = rank;
    });
  }

  return { positions, ranks, topologicalOrder, hasCycle };
}

/**
 * Transform a canonical WorkflowDefinitionSchema into positioned graph nodes,
 * scheduling dependency edges, optional data-reference edges, and validation issues.
 *
 * Pure function — no React or DOM dependency.
 */
export function buildWorkflowGraph(definition: WorkflowDefinitionSchema): WorkflowGraphResult {
  const issues: GraphValidationIssue[] = [];
  const stepById = new Map<string, StepDefinitionSchema>();
  const dependencyMap = new Map<string, string[]>();
  const seenIds = new Set<string>();

  for (const step of definition.steps) {
    if (seenIds.has(step.id)) {
      issues.push({
        kind: "duplicate_step_id",
        stepId: step.id,
        message: `Duplicate step ID '${step.id}' found in workflow definition.`,
      });
      continue;
    }
    seenIds.add(step.id);
    stepById.set(step.id, step);
    dependencyMap.set(
      step.id,
      step.depends_on.map((d) => d.step_id),
    );
    if (!KNOWN_STEP_TYPES.has(step.type)) {
      issues.push({
        kind: "unknown_step_type",
        stepId: step.id,
        message: `Step '${step.id}' declares unrecognized type '${step.type}'.`,
      });
    }
  }

  const dependencyEdges: GraphEdgeRecord[] = [];
  const dataRefEdges: GraphEdgeRecord[] = [];
  const seenDepEdges = new Set<string>();

  for (const step of stepById.values()) {
    for (const dep of step.depends_on) {
      if (!stepById.has(dep.step_id)) {
        issues.push({
          kind: "missing_dependency",
          stepId: step.id,
          message: `Step '${step.id}' depends on missing step '${dep.step_id}'.`,
        });
        continue;
      }
      const edgeId = `dep:${dep.step_id}->${step.id}`;
      if (!seenDepEdges.has(edgeId)) {
        seenDepEdges.add(edgeId);
        const conditionLabel = dep.when ? formatBranchConditionLabel(dep.when) : undefined;
        dependencyEdges.push({
          id: edgeId,
          source: dep.step_id,
          target: step.id,
          edgeKind: "dependency",
          isConditional: Boolean(dep.when),
          label: conditionLabel ?? dep.required_output ?? undefined,
        });
      }
    }

    for (const [inputKey, ref] of Object.entries(step.input_refs)) {
      if (!stepById.has(ref.step_id)) {
        issues.push({
          kind: "missing_dependency",
          stepId: step.id,
          message: `Step '${step.id}' input '${inputKey}' references missing step '${ref.step_id}'.`,
        });
        continue;
      }
      dataRefEdges.push({
        id: `ref:${ref.step_id}->${step.id}:${inputKey}`,
        source: ref.step_id,
        target: step.id,
        edgeKind: "data_ref",
        label: `${ref.output_key} → ${inputKey}`,
      });
    }
  }

  const layout = computeLayeredLayout(Array.from(stepById.keys()), dependencyMap);
  if (layout.hasCycle) {
    issues.push({
      kind: "cycle_detected",
      stepId: "",
      message: "Cycle detected in workflow step dependencies.",
    });
  }

  const nodes: PositionedNode[] = layout.topologicalOrder
    .map((id): PositionedNode | null => {
      const step = stepById.get(id);
      if (!step) return null;
      return {
        id: step.id,
        position: layout.positions[id] ?? { x: 0, y: 0 },
        data: {
          step,
          runtimeStep: null,
          hasRuntimeOverlay: false,
          isSelected: false,
          isHighlighted: false,
          isUnknownType: !KNOWN_STEP_TYPES.has(step.type),
          hasRetryPolicy: (step.retry_policy?.max_attempts ?? 1) > 1,
          requiresApproval: step.approval === "required",
          isAllSettledJoin: step.join_policy === "all_settled",
          dependencyCount: step.depends_on.length,
          inputRefCount: Object.keys(step.input_refs).length,
        },
      };
    })
    .filter((node): node is PositionedNode => node !== null);

  return {
    nodes,
    dependencyEdges,
    dataRefEdges,
    topologicalOrder: layout.topologicalOrder,
    issues,
    ranks: layout.ranks,
  };
}

/**
 * Pure status overlay helper: preserves node positions while injecting
 * persisted runtime step records and selection/highlight state.
 */
export function applyStepStatusOverlay(
  baseNodes: PositionedNode[],
  runtimeSteps: StepSummaryResponse[] | null | undefined,
  options: { selectedStepId?: string | null; highlightedStepId?: string | null } = {},
): PositionedNode[] {
  const byId = new Map<string, StepSummaryResponse>();
  if (runtimeSteps) {
    for (const st of runtimeSteps) {
      byId.set(st.step_id, st);
    }
  }
  const hasOverlay = runtimeSteps !== null && runtimeSteps !== undefined;
  return baseNodes.map((node) => ({
    ...node,
    data: {
      ...node.data,
      runtimeStep: byId.get(node.id) ?? null,
      hasRuntimeOverlay: hasOverlay,
      isSelected: options.selectedStepId === node.id,
      isHighlighted: options.highlightedStepId === node.id,
    },
  }));
}

export function getStepHandlerLabel(step: StepDefinitionSchema): string {
  if (step.type === "function" && step.function) return step.function;
  if (step.type === "tool" && step.tool) return step.tool;
  if (step.type === "agent" && step.provider) return `provider: ${step.provider}`;
  return "unspecified handler";
}
