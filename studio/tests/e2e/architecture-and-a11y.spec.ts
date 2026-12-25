import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const READER_TOKEN = process.env.STUDIO_E2E_READER_TOKEN ?? "";
const OPERATOR_TOKEN = process.env.STUDIO_E2E_OPERATOR_TOKEN ?? "";

async function assertNoSeriousA11yViolations(
  page: Parameters<typeof AxeBuilder>[0]["page"] extends never
    ? never
    : import("@playwright/test").Page,
  label: string,
) {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  const severe = results.violations.filter(
    (v) => v.impact === "critical" || v.impact === "serious",
  );
  if (severe.length > 0) {
    const summary = severe
      .map((v) => {
        const targets = v.nodes
          .slice(0, 5)
          .map(
            (n) =>
              `  - ${n.target.join(" ")} | ${n.html.slice(0, 120)} | ${n.failureSummary ?? ""}`,
          )
          .join("\n");
        return `[${v.impact}] ${v.id}: ${v.help} (${v.nodes.length} node(s))\n${targets}`;
      })
      .join("\n");
    throw new Error(`Accessibility violations on ${label}:\n${summary}`);
  }
}

test.describe("AgentRuntime Studio — architectural flows, /spans, db-check & automated a11y", () => {
  test("verifies conditional branches, ALL_SETTLED join, bounded loop, pagination totals, operator db-check, /spans, and axe-core checks", async ({
    page,
  }) => {
    test.skip(
      !READER_TOKEN || !OPERATOR_TOKEN,
      "STUDIO_E2E_READER_TOKEN and STUDIO_E2E_OPERATOR_TOKEN are required.",
    );

    const consoleErrors: string[] = [];
    page.on("pageerror", (err) => consoleErrors.push(err.message));

    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto("/");
    await expect(page.getByText("Runtime Online")).toBeVisible();
    await assertNoSeriousA11yViolations(page, "Connect screen");

    // 1. Connect as reader
    await page.getByLabel("Bearer token").fill(READER_TOKEN);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("e2e-reader (reader)")).toBeVisible();
    await assertNoSeriousA11yViolations(page, "Overview (reader)");

    // 2. Workflows pagination shows exact X-Total-Count total
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Workflows" })
      .click();
    await expect(page.getByText(/of\s+[789]/)).toBeVisible();
    await assertNoSeriousA11yViolations(page, "Workflows list");

    // 3. Runs pagination + inspect conditional branch DAG & ALL_SETTLED join
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Runs" })
      .click();
    await expect(page.getByText(/of\s+[89]/)).toBeVisible();
    await page
      .getByRole("table")
      .locator("tr", { hasText: "studio_conditional_branch" })
      .first()
      .getByRole("link", { name: "Inspect" })
      .click();

    await expect(page.getByTestId("dag-node-decide")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-fast_path")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-slow_path")).toHaveAttribute(
      "data-step-status",
      "skipped",
    );
    await expect(page.getByTestId("dag-node-summary_join")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByText("join:settled")).toBeVisible();
    await page.getByRole("button", { name: /slow_path/ }).click();
    await expect(page.getByText(/intentionally unselected conditional branch/i)).toBeVisible();
    await assertNoSeriousA11yViolations(page, "Run Inspector conditional branch");

    // 4. Verify backend /api/v1/runs/{id}/spans returns recorded_complete spans
    const runUrl = page.url();
    const runIdMatch = /\/runs\/([^/?#]+)/.exec(runUrl);
    expect(runIdMatch).not.toBeNull();
    const condRunId = runIdMatch?.[1] ?? "";
    const spansPayload = await page.evaluate(
      async ({ id, token }) => {
        const res = await fetch(`/api/v1/runs/${id}/spans`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        return { status: res.status, body: await res.json() };
      },
      { id: condRunId, token: READER_TOKEN },
    );
    expect(spansPayload.status).toBe(200);
    expect(spansPayload.body.telemetry_completeness).toBe("recorded_complete");
    expect(spansPayload.body.total_matching).toBeGreaterThanOrEqual(2);

    // 5. Inspect bounded loop run (lp_iter_0..2 all succeeded)
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Runs" })
      .click();
    await page
      .getByRole("table")
      .locator("tr", { hasText: "studio_composed_loop" })
      .first()
      .getByRole("link", { name: "Inspect" })
      .click();
    await expect(page.getByTestId("dag-node-lp_iter_0")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-lp_iter_1")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-lp_iter_2")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );

    // 6. Diagnostics page: reader sees disabled db check button
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Diagnostics" })
      .click();
    await expect(page.getByRole("button", { name: "Run db check" })).toBeDisabled();
    await assertNoSeriousA11yViolations(page, "Diagnostics (reader)");

    // 7. Reconnect as operator and run db check
    await page.getByRole("button", { name: "Disconnect" }).click();
    await page.getByLabel("Bearer token").fill(OPERATOR_TOKEN);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("e2e-operator (operator)")).toBeVisible();
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Diagnostics" })
      .click();
    await expect(page.getByRole("button", { name: "Run db check" })).toBeEnabled();
    await page.getByRole("button", { name: "Run db check" }).click();
    await expect(page.getByText(/ok/i).first()).toBeVisible();
    await assertNoSeriousA11yViolations(page, "Diagnostics (operator)");

    expect(consoleErrors).toEqual([]);
  });
});
