/**
 * Timed end to end: upload a synthetic export -> the worker processes the job ->
 * the report page renders, within the spec's budget (§11: "a new user goes from
 * upload to report in under 5 minutes"; plan Task 22).
 *
 * The real Python worker API runs under e2e/serve.ts. This spec starts the real
 * job loop beside it (worker/tests/e2e_poller.py: jobs.run_one) with the writer
 * model stubbed (fakes.StubWriterClient: a draft built from the request's
 * llm_view, no network). No API key exists in tests; the real API is never called.
 * Synthetic data only (e2e/fixtures).
 */
import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { E2E_ENV, e2eDatabaseUrl } from "./env";

/** §11: upload to report in under 5 minutes. */
const REPORT_BUDGET_MS = 5 * 60_000;

const fixture = (name: string) => path.join(import.meta.dirname, "fixtures", name);
let poller: ChildProcess | null = null;

test.beforeAll(async () => {
  test.setTimeout(150_000);
  poller = spawn("uv", ["run", "python", "tests/e2e_poller.py"], {
    cwd: path.join(import.meta.dirname, "..", "..", "worker"),
    stdio: ["ignore", "pipe", "inherit"],
    env: {
      ...process.env,
      ANTHROPIC_API_KEY: "", // belt and braces: the stub client never reads it
      E2E_STUB_WRITER: "1",
      DATABASE_URL: e2eDatabaseUrl(),
      ENCRYPTION_MASTER_KEY: E2E_ENV.ENCRYPTION_MASTER_KEY,
      JOB_POLL_SECONDS: "0.5",
    },
  });
  const proc = poller;
  // Ready once it has imported the engine and started polling.
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("e2e poller did not start")), 120_000);
    proc.stdout?.on("data", (chunk: Buffer) => {
      process.stdout.write(chunk);
      if (chunk.toString().includes("e2e poller ready")) {
        clearTimeout(timer);
        resolve();
      }
    });
    proc.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`e2e poller exited with code ${code}`));
    });
  });
});

test.afterAll(async () => {
  if (!poller || poller.exitCode != null) return;
  const proc = poller;
  const exited = new Promise((r) => proc.once("exit", r));
  proc.kill("SIGTERM");
  await exited;
});

async function signIn(page: Page, userId: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Test user id").fill(userId);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/settings\/accounts$/);
}

test("upload to report within the §11 budget, showing the engine's display strings", async ({ page }) => {
  test.setTimeout(REPORT_BUDGET_MS + 60_000);
  await signIn(page, `e2e-timed-${Date.now()}`);

  // The trader's own risk plan: $50 a trade, a 2R target.
  await page.goto("/upload");
  await page.getByRole("link", { name: "Set your risk and target" }).click();
  const plan = page.getByRole("form", { name: "Risk plan" });
  await plan.getByLabel("Risk per trade ($)").fill("50");
  await plan.getByRole("button", { name: "2R" }).click();
  await plan.getByRole("button", { name: "Save risk plan" }).click();
  await expect(plan.getByRole("status")).toContainText("Saved");

  const started = Date.now();
  await page.goto("/upload");
  await expect(page.getByRole("link", { name: "Set your risk and target" })).toHaveCount(0);
  await page.getByLabel("Fills export (CSV)").setInputFiles(fixture("tradovate-synthetic.csv"));
  await page.getByRole("button", { name: "Preview" }).click();
  const preview = page.getByRole("region", { name: "Preview" });
  await expect(preview.getByTestId("fills-trades")).toHaveText("9 fills → 4 trades");
  await preview.getByRole("button", { name: "Confirm and analyze" }).click();

  const accounts = page.getByRole("form", { name: "New accounts" });
  // Not "sim": sim accounts are left out of the analysis.
  for (const [name, kind] of [
    ["SYN-EVAL-2", "eval"],
    ["SYN-SIM-1", "funded"],
  ]) {
    const group = accounts.getByRole("group", { name });
    await group.getByLabel("Type", { exact: true }).selectOption(kind);
    await group.getByLabel("Commission per side").fill("0.35");
  }
  await accounts.getByRole("button", { name: "Save accounts and analyze" }).click();
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);

  // The page refreshes itself while pending; the report must appear within the budget.
  const report = page.getByRole("article", { name: "Report" });
  await expect(report.getByText(/^Over this record your net is /)).toBeVisible({
    timeout: Math.max(REPORT_BUDGET_MS - (Date.now() - started), 1),
  });
  const elapsed = Date.now() - started;
  console.log(`upload to report: ${(elapsed / 1000).toFixed(1)}s (budget ${REPORT_BUDGET_MS / 1000}s)`);
  expect(elapsed).toBeLessThan(REPORT_BUDGET_MS);

  // What the engine resolved, shown as is: rule sentences and the next-100 target columns.
  await expect(report.getByRole("checkbox", { name: "Adopt: Trade at most 1 contract" })).toBeVisible();
  await expect(report.getByRole("checkbox", { name: "Adopt: At most 2 trades a day" })).toBeVisible();
  const targets = report.locator('[data-section="next-100"] table.targets');
  await expect(targets.getByRole("columnheader")).toHaveText(["Metric", "Now", "Target, next 100 trades", "Why"]);
  const starter = targets.getByRole("row", { name: /Starter trades/ });
  await expect(starter.getByRole("cell", { name: "No baseline yet", exact: true })).toBeVisible();
  await expect(starter.getByRole("cell", { name: "50", exact: true })).toBeVisible();
  await expect(report.getByText("Not investment advice.")).toBeVisible();

  // Measured against the plan set above, in the engine's strings.
  const risk = report.locator('[data-section="risk"]');
  await expect(risk.getByRole("heading", { name: "Your risk plan" })).toBeVisible();
  await expect(risk.getByText("$50.00", { exact: true }).first()).toBeVisible();
  await expect(risk.getByText("2.00R", { exact: true })).toBeVisible();
  await expect(risk.getByRole("table", { name: "Your plan at the sizes you trade" })).toBeVisible();
});
