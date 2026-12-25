import { describe, expect, it } from "vitest";
import {
  applyStepStatusOverlay,
  buildWorkflowGraph,
  computeLayeredLayout,
} from "@/features/workflows/graph/workflowGraph";
import type { StepDefinitionSchema, WorkflowDefinitionSchema } from "@/types/api";

function makeStep(overrides: Partial<StepDefinitionSchema> & { id: string }): StepDefinitionSchema {
  return {
    type: "function",
    description: "",
    function: `fn_${overrides.id}`,
    tool: null,
    provider: null,
    allowed_tools: [],
    depends_on: [],
    inputs: {},
    input_refs: {},
    outputs: [],
    retry_policy: null,
    timeout_seconds: null,
    approval: "none",
    ...overrides,
  };
}

function makeWorkflow(steps: StepDefinitionSchema[]): WorkflowDefinitionSchema {
  return {
    name: "test_wf",
    version: "1.0.0",
    description: "",
    runtime: { max_concurrency: 4, timeout_seconds: 60 },
    budget: null,
    steps,
    metadata: {},
  };
}

describe("buildWorkflowGraph & computeLayeredLayout", () => {
  it("handles a diamond DAG deterministically regardless of input step order", () => {
    const stepsA = [
      makeStep({ id: "root", outputs: ["seed"] }),
      makeStep({
        id: "left",
        depends_on: [{ step_id: "root", required_output: null }],
        input_refs: { val: { step_id: "root", output_key: "seed" } },
      }),
      makeStep({
        id: "right",
        depends_on: [{ step_id: "root", required_output: null }],
      }),
      makeStep({
        id: "join",
        depends_on: [
          { step_id: "left", required_output: null },
          { step_id: "right", required_output: null },
        ],
      }),
    ];
    const stepsB = [...stepsA].reverse();

    const graphA = buildWorkflowGraph(makeWorkflow(stepsA));
    const graphB = buildWorkflowGraph(makeWorkflow(stepsB));

    expect(graphA.issues).toEqual([]);
    expect(graphA.nodes).toHaveLength(4);
    expect(graphA.dependencyEdges).toHaveLength(4);
    expect(graphA.dataRefEdges).toHaveLength(1);
    expect(graphA.topologicalOrder).toEqual(["root", "left", "right", "join"]);
    expect(graphA.ranks).toEqual({ root: 0, left: 1, right: 1, join: 2 });

    // Deterministic coordinates independent of input order.
    expect(graphA.nodes.map((n) => ({ id: n.id, pos: n.position }))).toEqual(
      graphB.nodes.map((n) => ({ id: n.id, pos: n.position })),
    );
  });

  it("supports multiple independent roots and disconnected components", () => {
    const wf = makeWorkflow([
      makeStep({ id: "alpha" }),
      makeStep({ id: "beta" }),
      makeStep({ id: "gamma", depends_on: [{ step_id: "beta", required_output: null }] }),
    ]);

    const graph = buildWorkflowGraph(wf);
    expect(graph.issues).toEqual([]);
    expect(graph.ranks).toEqual({ alpha: 0, beta: 0, gamma: 1 });
    expect(graph.dependencyEdges).toHaveLength(1);
  });

  it("reports duplicate IDs, missing dependencies, and unknown step types without repairing them", () => {
    const wf = makeWorkflow([
      makeStep({ id: "a", type: "custom_future" }),
      makeStep({ id: "a" }),
      makeStep({ id: "b", depends_on: [{ step_id: "missing_step", required_output: null }] }),
    ]);

    const graph = buildWorkflowGraph(wf);
    const kinds = graph.issues.map((i) => i.kind);
    expect(kinds).toContain("duplicate_step_id");
    expect(kinds).toContain("missing_dependency");
    expect(kinds).toContain("unknown_step_type");
    // Must not invent an edge to a missing node.
    expect(graph.dependencyEdges).toHaveLength(0);
  });

  it("detects cycles in dependency map", () => {
    const map = new Map<string, string[]>([
      ["a", ["b"]],
      ["b", ["a"]],
    ]);
    const layout = computeLayeredLayout(["a", "b"], map);
    expect(layout.hasCycle).toBe(true);
    expect(layout.topologicalOrder).toHaveLength(2);
  });

  it("preserves exact node positions when applying runtime status overlays", () => {
    const graph = buildWorkflowGraph(
      makeWorkflow([
        makeStep({ id: "s1" }),
        makeStep({ id: "s2", depends_on: [{ step_id: "s1", required_output: null }] }),
      ]),
    );
    const overlaid = applyStepStatusOverlay(
      graph.nodes,
      [
        {
          step_id: "s1",
          step_run_id: "sr1",
          logical_operation_id: "op1",
          status: "succeeded",
          attempt_count: 1,
          depends_on: [],
          output: { ok: true },
          error_code: null,
          error_message: null,
        },
        {
          step_id: "s2",
          step_run_id: "sr2",
          logical_operation_id: "op2",
          status: "unknown_outcome",
          attempt_count: 1,
          depends_on: ["s1"],
          output: null,
          error_code: "AMBIGUOUS",
          error_message: "Timeout after dispatch",
        },
      ],
      { selectedStepId: "s2" },
    );

    expect(overlaid[0]?.position).toEqual(graph.nodes[0]?.position);
    expect(overlaid[1]?.position).toEqual(graph.nodes[1]?.position);
    expect(overlaid[0]?.data.runtimeStep?.status).toBe("succeeded");
    expect(overlaid[1]?.data.runtimeStep?.status).toBe("unknown_outcome");
    expect(overlaid[1]?.data.isSelected).toBe(true);
    expect(overlaid[0]?.data.isSelected).toBe(false);
  });

  it("marks conditional branch edges and ALL_SETTLED join nodes", () => {
    const graph = buildWorkflowGraph(
      makeWorkflow([
        makeStep({ id: "decide", outputs: ["route"] }),
        makeStep({
          id: "fast",
          depends_on: [
            {
              step_id: "decide",
              required_output: null,
              when: { output_key: "route", operator: "eq", value: "fast" },
            },
          ],
        }),
        makeStep({
          id: "join",
          join_policy: "all_settled",
          depends_on: [{ step_id: "fast", required_output: null }],
        }),
      ]),
    );
    const condEdge = graph.dependencyEdges.find((e) => e.id === "dep:decide->fast");
    expect(condEdge?.isConditional).toBe(true);
    expect(condEdge?.label).toBe('when route eq "fast"');
    const joinNode = graph.nodes.find((n) => n.id === "join");
    expect(joinNode?.data.isAllSettledJoin).toBe(true);
  });
});
