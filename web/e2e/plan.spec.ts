import { expect, test, type Page } from "@playwright/test";
import { eq } from "drizzle-orm";
import { createDb, type Db } from "../db";
import * as s from "../db/schema";
import { LocalKeyWrapper, encryptJson } from "../lib/crypto";
import { PLAN_ENGINE_RESULT, PLAN_REPORT } from "../test/fixtures/plan-report";
import { E2E_ENV, e2eDatabaseUrl } from "./env";

// Adopting rules from a report (Task 24). The report is seeded straight into
// the e2e database, sealed with the test master key. Synthetic data only.
const wrapper = LocalKeyWrapper.fromBase64(E2E_ENV.ENCRYPTION_MASTER_KEY);
let db: Db;
let close: () => Promise<void>;

test.beforeAll(() => {
  ({ db, close } = createDb(e2eDatabaseUrl()));
});
test.afterAll(async () => {
  await close();
});

async function signIn(page: Page, userId: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Test user id").fill(userId);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(/\/settings\/accounts$/);
}

test("adopting 2 of 4 rules stores those 2; a re-adopt starts a new cycle only after confirming", async ({ page }) => {
  const user = `e2e-plan-${Date.now()}`;
  const [trader] = await db.insert(s.traders).values({ clerkUserId: `test_${user}` }).returning();
  const ctx = { table: "reports", traderId: trader.id };
  const [report] = await db
    .insert(s.reports)
    .values({
      traderId: trader.id,
      kind: "initial",
      status: "ready",
      reportEnc: await encryptJson(PLAN_REPORT, wrapper, ctx),
      engineResultEnc: await encryptJson(PLAN_ENGINE_RESULT, wrapper, ctx),
    })
    .returning();
  const plans = () => db.select().from(s.plans).where(eq(s.plans.traderId, trader.id));

  await signIn(page, user);
  await page.goto(`/reports/${report.id}`);
  const report_ = page.getByRole("article", { name: "Report" });
  await report_.getByRole("checkbox", { name: "Adopt: At most 2 trades a day" }).check();
  await report_.getByRole("checkbox", { name: /Adopt: After a losing trade, wait 15 minutes/ }).check();
  await page.getByRole("button", { name: "Adopt selected rules" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Adopted" })).toContainText("cycle 1");
  expect(await plans()).toHaveLength(1);

  await page.goto("/dashboard");
  const rules = page.getByRole("list", { name: "Adopted rules" });
  await expect(rules.getByRole("listitem")).toHaveText([
    "At most 2 trades a day",
    "After a losing trade, wait 15 minutes before the next entry",
  ]);
  await expect(page.getByRole("heading", { name: /^Cycle 1, adopted/ })).toBeVisible();

  // Back on the report the adopted rules start ticked.
  await page.goto(`/reports/${report.id}`);
  await expect(report_.getByRole("checkbox", { name: "Adopt: At most 2 trades a day" })).toBeChecked();
  await expect(report_.getByRole("checkbox", { name: "Adopt: Don't size up after a loss" })).not.toBeChecked();

  // Re-adopt: a confirm step first; Cancel stores nothing.
  await report_.getByRole("checkbox", { name: "Adopt: Don't size up after a loss" }).check();
  await page.getByRole("button", { name: "Adopt selected rules" }).click();
  const dialog = page.getByRole("alertdialog", { name: "Start a new cycle?" });
  await expect(dialog).toContainText("starts cycle 2");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toHaveCount(0);
  expect(await plans()).toHaveLength(1);

  await page.getByRole("button", { name: "Adopt selected rules" }).click();
  await page.getByRole("alertdialog", { name: "Start a new cycle?" }).getByRole("button", { name: "Start a new cycle" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Adopted" })).toContainText("cycle 2");
  expect((await plans()).map((p) => p.cycleNo).sort()).toEqual([1, 2]);
  await page.goto("/dashboard");
  await expect(page.getByRole("list", { name: "Adopted rules" }).getByRole("listitem")).toHaveCount(3);
});
