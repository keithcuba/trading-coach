/**
 * The orders export through to reports (exit discipline): upload synthetic fills
 * with their orders export, see exit_at_plan ("Exit only at your stop or your
 * target") offered on the report, adopt it, upload again, and see the dashboard
 * measure it from the orders.
 *
 * Jobs run on the real job loop (worker/tests/e2e_poller.py) with the writer model
 * stubbed (fakes.StubWriterClient: a draft built from the request's llm_view, which
 * adopts any process rule the engine offers). No API key exists in tests; the real
 * API is never called. Synthetic data only (e2e/fixtures/exits-*, from
 * worker/tests/synth.py); the orders files are in the real Tradovate Orders export
 * layout (final-state rows on a fixed UTC-5 clock, no cancel time), invented values.
 */
import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { createDb, type Db } from "../db";
import { E2E_ENV, e2eDatabaseUrl } from "./env";

const fixture = (name: string) => path.join(import.meta.dirname, "fixtures", name);
// Upload 1 is dated before, upload 2 after this moment (worker/tests/synth.py ADOPTED_AT).
const ADOPTED_AT = "2026-09-15T12:00:00Z";
const EXIT_RULE = "Exit only at your stop or your target";

let poller: ChildProcess | null = null;
let db: Db;
let close: () => Promise<void>;

test.beforeAll(async () => {
  test.setTimeout(150_000);
  ({ db, close } = createDb(e2eDatabaseUrl()));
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
  await close();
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

async function chooseFiles(page: Page, n: 1 | 2) {
  await page.goto("/upload");
  await page.getByLabel("Fills export (CSV)").setInputFiles(fixture(`exits-${n}-fills.csv`));
  await page.getByLabel("Orders export (CSV, optional)").setInputFiles(fixture(`exits-${n}-orders.csv`));
  await page.getByRole("button", { name: "Preview" }).click();
  return page.getByRole("region", { name: "Preview" });
}

test("an orders export reaches the report (exit_at_plan) and the progress measures it after the next upload", async ({ page }) => {
  test.setTimeout(240_000);
  const user = `e2e-exits-${Date.now()}`;
  await signIn(page, user);

  // Upload 1: 20 trades, every third exit by hand. The preview reads the orders too.
  const preview = await chooseFiles(page, 1);
  await expect(preview.getByTestId("fills-trades")).toHaveText("40 fills → 20 trades");
  await expect(preview.getByTestId("orders")).toHaveText("66 orders, of which 20 stop orders");
  await preview.getByRole("button", { name: "Confirm and analyze" }).click();
  const accounts = page.getByRole("form", { name: "New accounts" });
  const acct = accounts.getByRole("group", { name: "SYN-EXIT-EVAL-9" });
  await acct.getByLabel("Type", { exact: true }).selectOption("eval");
  await acct.getByLabel("Commission per side").fill("0.62");
  await accounts.getByRole("button", { name: "Save accounts and analyze" }).click();
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);

  // The report offers the process rule the engine found from the orders. Adopt it.
  const report = page.getByRole("article", { name: "Report" });
  await expect(report.getByRole("heading", { name: "Your playbook" })).toBeVisible({ timeout: 60_000 });
  const adopt = report.getByRole("checkbox", { name: `Adopt: ${EXIT_RULE}` });
  await expect(adopt).toBeVisible();
  await adopt.check();
  await page.getByRole("button", { name: "Adopt selected rules" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Adopted" })).toContainText("cycle 1");
  const { rows } = await db.$client.query<{ id: string }>("SELECT id FROM traders WHERE clerk_user_id = $1", [`test_${user}`]);
  await db.$client.query("UPDATE plans SET adopted_at = $1 WHERE trader_id = $2", [ADOPTED_AT, rows[0].id]);
  const { rows: stored } = await db.$client.query<{ n: number }>("SELECT count(*)::int AS n FROM orders WHERE trader_id = $1", [rows[0].id]);
  expect(stored[0].n).toBe(66);

  await page.goto("/dashboard");
  await expect(page.getByText("No progress yet")).toBeVisible();

  // Upload 2: 30 trades after adoption, with their orders; the account is known now.
  const second = await chooseFiles(page, 2);
  await expect(second.getByTestId("n-orders")).toHaveText("96");
  await second.getByRole("button", { name: "Confirm and analyze" }).click();
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("article", { name: "Report" }).getByRole("heading", { name: "Your playbook" })).toBeVisible({
    timeout: 60_000,
  });

  // The dashboard measures exit_at_plan from the orders: every day measured.
  await page.goto("/dashboard");
  await expect(page.getByTestId("cycle-progress")).toHaveText("30 of 100 trades this cycle");
  const adherence = page.getByRole("list", { name: "Rule adherence" }).getByRole("listitem");
  await expect(adherence).toHaveCount(1);
  await expect(adherence.first()).toContainText(`${EXIT_RULE}: kept on 9 of 15 days (24 of 30 trades)`);
  await expect(adherence.first()).not.toContainText("couldn't be measured");
});
