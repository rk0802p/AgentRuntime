import { expect, test } from "@playwright/test";

const READER_TOKEN = process.env.STUDIO_E2E_READER_TOKEN ?? "";
const SCREENSHOT_DIR = process.env.STUDIO_E2E_SCREENSHOT_DIR;

test.describe("AgentRuntime Studio Stage 14A — cross-stack verification", () => {
  test("verifies health, auth rejection, real data inspection, zero mutations, and screenshots", async ({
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

    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: `${SCREENSHOT_DIR}/connect-1366x768.png`, fullPage: true });
    }

    // Invalid token is rejected with real 401.
    await page.getByLabel("Bearer token").fill("invalid-token-00000000000000");
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("Invalid authentication credentials.")).toBeVisible();

    // Valid reader token connects cleanly.
    await page.getByLabel("Bearer token").fill(READER_TOKEN);
    await page.getByRole("button", { name: "Connect" }).click();
    await expect(page.getByText("Session active")).toBeVisible();

    // Real authoritative metrics from SQLite render on Overview.
    await expect(page.getByRole("heading", { name: "Runtime Summary" })).toBeVisible();
    await expect(page.getByText("studio_fixture_pipeline")).toBeVisible();
    await expect(page.getByText("studio_fixture_approval")).toBeVisible();

    // Verify no bearer token persisted in browser storage or URL.
    const storageCheck = await page.evaluate(() => ({
      localLen: window.localStorage.length,
      sessionLen: window.sessionStorage.length,
      href: window.location.href,
    }));
    expect(storageCheck.localLen).toBe(0);
    expect(storageCheck.sessionLen).toBe(0);
    expect(storageCheck.href).not.toContain(READER_TOKEN);

    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: `${SCREENSHOT_DIR}/overview-1366x768.png`, fullPage: true });
    }

    // Navigate to Workflows and verify real records.
    await page.getByRole("link", { name: "Workflows" }).click();
    await expect(page.getByText("studio_fixture_pipeline")).toBeVisible();
    await expect(page.getByText("studio_fixture_approval")).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: `${SCREENSHOT_DIR}/workflows-1366x768.png`, fullPage: true });
    }

    // Navigate to Runs and filter by status.
    await page.getByRole("link", { name: "Runs" }).click();
    const runsTable = page.getByRole("table");
    await expect(runsTable.getByText("Succeeded")).toBeVisible();
    await expect(runsTable.getByText("Waiting Approval")).toBeVisible();
    await page.getByLabel("Status").selectOption("waiting_approval");
    await expect(runsTable.getByText("studio_fixture_approval")).toBeVisible();
    await expect(runsTable.getByText("studio_fixture_pipeline")).toHaveCount(0);
    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: `${SCREENSHOT_DIR}/runs-1366x768.png`, fullPage: true });
    }

    // Navigate to Diagnostics and confirm raw DB path is hidden.
    await page.getByRole("link", { name: "Diagnostics" }).click();
    await expect(page.getByText("studio-e2e-policy@1.0.0")).toBeVisible();
    await expect(page.getByText("Hidden in UI")).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: `${SCREENSHOT_DIR}/diagnostics-1366x768.png`, fullPage: true });
    }

    // Capture 1920x1080 and 390x844 mobile viewport screenshots of Overview.
    await page.getByRole("link", { name: "Overview" }).click();
    await expect(page.getByRole("heading", { name: "Runtime Summary" })).toBeVisible();
    if (SCREENSHOT_DIR) {
      await page.setViewportSize({ width: 1920, height: 1080 });
      await page.screenshot({ path: `${SCREENSHOT_DIR}/overview-1920x1080.png`, fullPage: true });
      await page.setViewportSize({ width: 390, height: 844 });
      await page.screenshot({ path: `${SCREENSHOT_DIR}/overview-390x844.png`, fullPage: true });
    }

    // Verify ZERO mutating HTTP requests occurred during read-only inspection.
    const mutating = apiMethods.filter((entry) => !entry.startsWith("GET "));
    expect(mutating).toEqual([]);

    // Disconnect clears session cleanly.
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.getByRole("button", { name: "Disconnect" }).click();
    await expect(page.getByRole("heading", { name: "Connect to Local Runtime" })).toBeVisible();
  });
});
