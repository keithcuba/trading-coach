import { execFileSync } from "node:child_process";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { createDb, type Db } from "../db";
import { E2E_ENV, e2eDatabaseUrl } from "./env";

// The plan Task 26 replay: the first 120 golden-like synthetic decisions in two
// uploads through the UI (e2e/fixtures/cycle-{1,2}.csv, from worker/tests/synth.py),
// adopting the starter rules in between, then one cycle review. Jobs run with the
// worker's stub coach model (worker/tests/run_jobs.py): no API key exists and the
// real API is never called. Synthetic data only.
const fixture = (name: string) => path.join(import.meta.dirname, "fixtures", name);
// The synthetic history is dated in the past (September to November 2026); the plan
// is adopted between the two uploads, so the test moves adopted_at to that moment,
// 2026-09-15 12:00 UTC (worker/tests/synth.py ADOPTED_AT).
const ADOPTED_AT = "2026-09-15T12:00:00Z";

let db: Db;
let close: () => Promise<void>;
test.beforeAll(() => {
  ({ db, close } = createDb(e2eDatabaseUrl()));
});
test.afterAll(async () => {
  await close();
});

function runJobs(): number[] {
  const out = execFileSync("uv", ["run", "python", "tests/run_jobs.py"], {
    cwd: path.join(import.meta.dirname, "..", "..", "worker"),
    env: { ...process.env, ...E2E_ENV, DATABASE_URL: e2eDatabaseUrl() },
    encoding: "utf8",
  });
  return (JSON.parse(out.trim().split("\n").pop() ?? "{}") as { ran: number[] }).ran;
}

async function signIn(page: Page, userId: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Test user id").fill(userId);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/settings\/accounts$/);
}

async function upload(page: Page, file: string) {
  await page.goto("/upload");
  await page.getByLabel("Fills export (CSV)").setInputFiles(fixture(file));
  await page.getByRole("button", { name: "Preview" }).click();
  await page.getByRole("region", { name: "Preview" }).getByRole("button", { name: "Confirm and analyze" }).click();
}

test("two uploads, adopt in between, then exactly one cycle review whose numbers all resolve", async ({ page }) => {
  test.setTimeout(240_000);
  const user = `e2e-cycle-${Date.now()}`;
  await signIn(page, user);
  const traderId = async () =>
    (await db.$client.query<{ id: string }>("SELECT id FROM traders WHERE clerk_user_id = $1", [`test_${user}`])).rows[0].id;

  // Upload 1: the first 20 decisions. A new account: say what it is.
  await upload(page, "cycle-1.csv");
  const accounts = page.getByRole("form", { name: "New accounts" });
  const acct = accounts.getByRole("group", { name: "SYN-CYCLE-EVAL-7" });
  await acct.getByLabel("Type", { exact: true }).selectOption("eval");
  await acct.getByLabel("Commission per side").fill("0.62");
  await accounts.getByRole("button", { name: "Save accounts and analyze" }).click();
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);
  expect(runJobs()).toHaveLength(1);

  // The starter report (20 decisions: level new). Adopt both starter rules.
  const report = page.getByRole("article", { name: "Report" });
  await expect(report.getByRole("heading", { name: "Your playbook" })).toBeVisible({ timeout: 30_000 });
  await report.getByRole("checkbox", { name: "Adopt: Trade at most 1 contract" }).check();
  await report.getByRole("checkbox", { name: "Adopt: At most 2 trades a day" }).check();
  await page.getByRole("button", { name: "Adopt selected rules" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Adopted" })).toContainText("cycle 1");
  await db.$client.query("UPDATE plans SET adopted_at = $1 WHERE trader_id = $2", [ADOPTED_AT, await traderId()]);

  await page.goto("/dashboard");
  await expect(page.getByText("No progress yet")).toBeVisible();

  // Upload 2: the next 100 decisions, all after adoption. The account is known now.
  await upload(page, "cycle-2.csv");
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);
  const ran = runJobs();
  expect(ran).toHaveLength(2); // the upload's report, then the cycle review it queued

  // The dashboard: progress and adherence after the upload, and the review link.
  await page.goto("/dashboard");
  await expect(page.getByTestId("cycle-progress")).toHaveText("100 of 100 trades this cycle · cycle complete");
  const adherence = page.getByRole("list", { name: "Rule adherence" });
  await expect(adherence.getByRole("listitem")).toHaveCount(2);
  await expect(adherence.getByRole("listitem").nth(1)).toContainText(/At most 2 trades a day: kept on \d+ of \d+ days/);
  await expect(page.getByRole("table", { name: "Target progress" })).toContainText("of 50");
  await page.getByRole("link", { name: "Read your cycle 1 review" }).click();

  const review = page.getByRole("region", { name: "Cycle 1 review" });
  await expect(review).toBeVisible();
  const rows = review.getByRole("table", { name: "What changed" }).getByRole("row");
  await expect(rows).toHaveCount(1 + 5); // header + expectancy, win rate, trades per day, two rules
  await expect(review.getByRole("list", { name: "Keep or drop" }).getByRole("listitem")).toHaveCount(2);
  // Every number resolved: no field ref left anywhere on the page, and each row shows
  // engine display strings and the engine's verdict.
  const main = await page.getByRole("main").innerText();
  expect(main).not.toMatch(/[{}]/);
  for (let i = 1; i <= 5; i++) {
    const cells = rows.nth(i).getByRole("cell"); // before, this cycle, verdict, note
    await expect(cells.nth(2)).toHaveText(/^(Beyond noise|Maybe real, not proven|Within noise|Too early to tell)$/);
    // the stub's note cites the before and after fields: resolved, they read exactly
    // as the engine's own display strings beside them
    const [before, after, note] = await Promise.all([0, 1, 3].map((k) => cells.nth(k).innerText()));
    if (before !== "n/a") expect(note).toContain(before);
    if (after !== "n/a") expect(note).toContain(after);
  }
  await expect(rows.nth(1)).toContainText("$");

  // Once: running the queue again, or another upload, starts no second review.
  expect(runJobs()).toEqual([]);
  await upload(page, "cycle-2.csv");
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);
  expect(runJobs()).toHaveLength(1);
  const { rows: cycles } = await db.$client.query("SELECT id FROM reports WHERE trader_id = $1 AND kind = 'cycle'", [
    await traderId(),
  ]);
  expect(cycles).toHaveLength(1);
});
