import { expect, test } from "@playwright/test";

const READER_TOKEN = process.env.STUDIO_E2E_READER_TOKEN ?? "";
const SCREENSHOT_DIR = process.env.STUDIO_E2E_SCREENSHOT_DIR;
const TRACE_JSONL_PATH = process.env.STUDIO_E2E_TRACE_OUT;

test.describe("AgentRuntime Studio Stage 14A/14B — cross-stack verification", () => {
  test("verifies DAG visualization, run/step/attempt inspection, events, traces, version pinning, and zero mutations", async ({
    page,
  }) => {
    test.skip(!READER_TOKEN, "STUDIO_E2E_READER_TOKEN not set for cross-stack E2E test.");

    const apiMethods: string[] = [];
    page.on("request", (req) => {
      if (req.url().includes("/api/") || req.url().endsWith("/health")) {
        apiMethods.push(`${req.method()} ${new URL(req.url()).pathname}`);
      }
    });

    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto("/");

    // Runtime health badge resolves against real FastAPI server.
    await expect(page.getByText("Runtime Online")).toBeVisible();

    // Invalid token is rejected with real 401.
    await page.getByLabel("Bearer token").fill("invalid-token-00000000000000");
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("Invalid authentication credentials.")).toBeVisible();

    // Valid reader token connects cleanly.
    await page.getByLabel("Bearer token").fill(READER_TOKEN);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText(/Session active|e2e-reader \(reader\)/)).toBeVisible();

    // Confirm zero bearer token persistence in browser storage or URL.
    const storageCheck = await page.evaluate(() => ({
      localLen: window.localStorage.length,
      sessionLen: window.sessionStorage.length,
      href: window.location.href,
    }));
    expect(storageCheck.localLen).toBe(0);
    expect(storageCheck.sessionLen).toBe(0);
    expect(storageCheck.href).not.toContain(READER_TOKEN);

    // 1. Navigate to Workflows -> open studio_diamond_dag detail view.
    await page.getByRole("link", { name: "Workflows" }).click();
    await expect(page.getByRole("link", { name: "studio_diamond_dag" }).first()).toBeVisible();
    await page.getByRole("link", { name: "studio_diamond_dag" }).first().click();

    await expect(page.getByText("Static definition view")).toBeVisible();
    await expect(page.getByTestId("dag-node-seed")).toBeVisible();
    await expect(page.getByTestId("dag-node-branch_a")).toBeVisible();
    await expect(page.getByTestId("dag-node-branch_b")).toBeVisible();
    await expect(page.getByTestId("dag-node-join")).toBeVisible();

    // Keyboard-accessible step navigator selects branch_a.
    await page.getByRole("button", { name: /branch_a/ }).click();
    await expect(
      page
        .getByRole("complementary", { name: "Selected step definition inspector" })
        .getByText("branch_a"),
    ).toBeVisible();

    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/workflow-detail-dag-1366x768.png`,
        fullPage: true,
      });
    }

    // 2. Open studio_diamond_dag run in Run Inspector.
    await page.getByRole("link", { name: "Runs" }).click();
    const runsTable = page.getByRole("table");
    const diamondRow = runsTable.locator("tr", { hasText: "studio_diamond_dag" }).first();
    await diamondRow.getByRole("link", { name: "Inspect" }).click();

    await expect(page.getByTestId("dag-node-seed")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-branch_a")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-branch_b")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    await expect(page.getByTestId("dag-node-join")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );

    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-inspector-diamond-1366x768.png`,
        fullPage: true,
      });
      await page.setViewportSize({ width: 1920, height: 1080 });
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-inspector-diamond-1920x1080.png`,
        fullPage: true,
      });
      await page.setViewportSize({ width: 390, height: 844 });
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-inspector-diamond-390x844.png`,
        fullPage: true,
      });
      await page.setViewportSize({ width: 1366, height: 768 });
    }

    // 3. Events tab — authoritative sequence ordering & cross-panel click.
    await page.getByRole("tab", { name: /Events/ }).click();
    await expect(page.getByText("#1", { exact: true })).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-events-timeline-1366x768.png`,
        fullPage: true,
      });
    }

    // Click a step badge on an event to jump back to Execution Graph with that step selected.
    await page.getByRole("button", { name: "step:seed" }).first().click();
    await expect(page.getByRole("tab", { name: "Execution Graph" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect(
      page.getByRole("complementary", { name: "Step execution inspector" }).getByText("seed"),
    ).toBeVisible();

    // 4. Traces tab — persisted trace segments & optional JSONL waterfall upload.
    await page.getByRole("tab", { name: /Traces/ }).click();
    await expect(page.getByRole("heading", { name: /^Persisted trace segments/ })).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-traces-empty-1366x768.png`,
        fullPage: true,
      });
    }

    if (TRACE_JSONL_PATH) {
      await page.locator('input[type="file"]').setInputFiles(TRACE_JSONL_PATH);
      await expect(page.getByText("Relative Timeline")).toBeVisible();
      if (SCREENSHOT_DIR) {
        await page.screenshot({
          path: `${SCREENSHOT_DIR}/run-traces-waterfall-1366x768.png`,
          fullPage: true,
        });
      }
    }

    // 5. Failure propagation — fail_step failed, downstream skipped, independent succeeded.
    const runsNav = page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Runs" });
    await runsNav.click();
    const failRow = page
      .getByRole("table")
      .locator("tr", { hasText: "studio_failure_branch" })
      .first();
    await failRow.getByRole("link", { name: "Inspect" }).click();
    await expect(page.getByTestId("dag-node-fail_step")).toHaveAttribute(
      "data-step-status",
      "failed",
    );
    await expect(page.getByTestId("dag-node-downstream_skipped")).toHaveAttribute(
      "data-step-status",
      "skipped",
    );
    await expect(page.getByTestId("dag-node-independent_ok")).toHaveAttribute(
      "data-step-status",
      "succeeded",
    );
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-inspector-failure-1366x768.png`,
        fullPage: true,
      });
    }

    // 6. Retry history — multiple attempts preserved on flaky step.
    await runsNav.click();
    const retryRow = page
      .getByRole("table")
      .locator("tr", { hasText: "studio_retry_demo" })
      .first();
    await retryRow.getByRole("link", { name: "Inspect" }).click();
    await page.getByRole("button", { name: /flaky/ }).click();
    await expect(page.getByText("Attempt #1")).toBeVisible();
    await expect(page.getByText("Attempt #2")).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-inspector-retry-1366x768.png`,
        fullPage: true,
      });
    }

    // 7. Approval waiting — read-only notice, zero active approve/reject buttons.
    await runsNav.click();
    const appRow = page
      .getByRole("table")
      .locator("tr", { hasText: "studio_fixture_approval" })
      .first();
    await appRow.getByRole("link", { name: "Inspect" }).click();
    await expect(page.getByText("Run paused awaiting human approval")).toBeVisible();
    await expect(page.getByRole("button", { name: /^Approve$/i })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /^Reject$/i })).toHaveCount(0);
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/run-inspector-approval-1366x768.png`,
        fullPage: true,
      });
    }

    // 8. Historical version pinning — v1 run shows 1 step, v2 run shows 2 steps.
    await runsNav.click();
    const v1Row = page
      .getByRole("table")
      .locator("tr", { hasText: "studio_fixture_pipeline" })
      .filter({ hasText: "v1.0.0" })
      .first();
    await v1Row.getByRole("link", { name: "Inspect" }).click();
    await expect(page.getByTestId("dag-node-compute")).toBeVisible();
    await expect(page.getByTestId("dag-node-finalize")).toHaveCount(0);

    await runsNav.click();
    const v2Row = page
      .getByRole("table")
      .locator("tr", { hasText: "studio_fixture_pipeline" })
      .filter({ hasText: "v2.0.0" })
      .first();
    await v2Row.getByRole("link", { name: "Inspect" }).click();
    await expect(page.getByTestId("dag-node-compute")).toBeVisible();
    await expect(page.getByTestId("dag-node-finalize")).toBeVisible();

    // 9. Verify ZERO mutating HTTP requests occurred during entire inspection.
    const mutating = apiMethods.filter((entry) => !entry.startsWith("GET "));
    expect(mutating).toEqual([]);

    // 10. Disconnect clears session cleanly.
    await page.getByRole("button", { name: "Disconnect" }).click();
    await expect(page.getByRole("heading", { name: "Connect to Local Runtime" })).toBeVisible();
  });
});
