import { expect, test } from "@playwright/test";

const READER_TOKEN = process.env.STUDIO_E2E_READER_TOKEN ?? "";
const OPERATOR_TOKEN = process.env.STUDIO_E2E_OPERATOR_TOKEN ?? "";
const SCREENSHOT_DIR = process.env.STUDIO_E2E_SCREENSHOT_DIR;

test.describe("AgentRuntime Studio Stage 14C — operational controls, approvals & replay", () => {
  test("verifies reader RBAC, replay zero-side-effects, tool inventory, operator run submit/start, and approval decision", async ({
    page,
  }) => {
    test.skip(
      !READER_TOKEN || !OPERATOR_TOKEN,
      "STUDIO_E2E_READER_TOKEN and STUDIO_E2E_OPERATOR_TOKEN are required.",
    );

    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto("/");

    await expect(page.getByText("Runtime Online")).toBeVisible();

    // 1. Connect as reader -> server-derived identity from GET /api/v1/auth/me
    await page.getByLabel("Bearer token").fill(READER_TOKEN);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("e2e-reader (reader)")).toBeVisible();

    // 2. Reader sees Approval Inbox with controls disabled
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Approvals" })
      .click();
    await expect(page.getByRole("heading", { name: "action.sensitive" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Approve Request" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Reject Request" })).toBeDisabled();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/stage14c-approvals-reader-1366x768.png`,
        fullPage: true,
      });
    }

    // 3. Reader inspects Tool Registry
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Tools" })
      .click();
    await expect(page.getByText("math.double")).toBeVisible();
    await expect(page.getByText("action.sensitive")).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/stage14c-tools-1366x768.png`,
        fullPage: true,
      });
    }

    // 4. Reader runs side-effect-free Replay Verification on studio_diamond_dag
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Runs" })
      .click();
    await page
      .getByRole("table")
      .locator("tr", { hasText: "studio_diamond_dag" })
      .first()
      .getByRole("link", { name: "Inspect" })
      .click();
    await page.getByRole("tab", { name: "Replay Verify" }).click();
    await page.getByRole("button", { name: "Verify Replay" }).click();
    await expect(page.getByTestId("replay-live-model-calls")).toHaveText("0");
    await expect(page.getByTestId("replay-live-tool-calls")).toHaveText("0");
    await expect(page.getByTestId("replay-mcp-connections")).toHaveText("0");
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/stage14c-replay-verified-1366x768.png`,
        fullPage: true,
      });
    }

    // 5. Disconnect and reconnect as operator (session isolation)
    await page.getByRole("button", { name: "Disconnect" }).click();
    await expect(page.getByLabel("Bearer token")).toBeVisible();
    await page.getByLabel("Bearer token").fill(OPERATOR_TOKEN);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("e2e-operator (operator)")).toBeVisible();

    // 6. Operator submits a pending run (202 Accepted) and explicitly starts it
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Workflows" })
      .click();
    await page.getByRole("link", { name: "studio_diamond_dag" }).first().click();
    await page.getByRole("button", { name: "Submit Run" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/stage14c-submit-dialog-1366x768.png`,
        fullPage: true,
      });
    }
    await page.getByRole("button", { name: "Submit Run (202)" }).click();
    await expect(page.getByText("Run accepted (pending)")).toBeVisible();
    await page.getByRole("button", { name: "Open Run Inspector" }).click();
    await expect(page.getByRole("button", { name: "Start Run" })).toBeEnabled();
    await page.getByRole("button", { name: "Start Run" }).click();
    await expect(page.getByText("Run transition acknowledged: succeeded")).toBeVisible();

    // 7. Operator approves the pending request in Approval Inbox
    await page
      .getByRole("navigation", { name: "Primary navigation" })
      .getByRole("link", { name: "Approvals" })
      .click();
    await expect(page.getByRole("button", { name: "Approve Request" })).toBeEnabled();
    await page.getByRole("button", { name: "Approve Request" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.getByLabel("Decision note (optional)").fill("Approved during Stage 14C E2E check.");
    await page.getByRole("button", { name: "Approve", exact: true }).click();
    await expect(page.getByText("Decision recorded: approved")).toBeVisible();

    // Historical approved decision appears under "All statuses"
    await page.getByLabel("Filter approvals by status").selectOption("all");
    await expect(
      page.getByRole("region", { name: "Approval review panel" }).getByText(/e2e-operator/),
    ).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: `${SCREENSHOT_DIR}/stage14c-approvals-operator-decided-1366x768.png`,
        fullPage: true,
      });
    }

    // Confirm zero token persistence across entire session
    const storageCheck = await page.evaluate(() => ({
      localLen: window.localStorage.length,
      sessionLen: window.sessionStorage.length,
      href: window.location.href,
    }));
    expect(storageCheck.localLen).toBe(0);
    expect(storageCheck.sessionLen).toBe(0);
    expect(storageCheck.href).not.toContain(OPERATOR_TOKEN);
    expect(storageCheck.href).not.toContain(READER_TOKEN);
  });
});
