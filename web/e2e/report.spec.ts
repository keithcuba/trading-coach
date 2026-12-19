import { expect, test, type Page } from "@playwright/test";
import { extractText, getDocumentProxy } from "unpdf";
import { createDb, type Db } from "../db";
import { LocalKeyWrapper } from "../lib/crypto";
import { HELD_MESSAGE } from "../lib/report-labels";
import { READY_REPORT } from "../test/fixtures/report";
import { countTraderRows, seedReport, seedTraderEverywhere } from "../test/seed";
import { E2E_ENV, e2eDatabaseUrl } from "./env";

// Reports are seeded straight into the e2e database, sealed with the test
// master key the server uses (E2E_ENV). Synthetic data only.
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

/** A trader with rows in every table, whose test-provider user id is `user`. */
const seedUser = (user: string) => seedTraderEverywhere(db, wrapper, `test_${user}`);

test("a ready report renders in the §8.4 order; another trader gets a 404", async ({ page, browser }) => {
  const user = `e2e-report-${Date.now()}`;
  const { ready } = await seedUser(user);
  await signIn(page, user);
  await page.goto(`/reports/${ready.id}`);

  const report = page.getByRole("article", { name: "Report" });
  await expect(report.getByText(READY_REPORT.headline)).toBeVisible();
  const headings = await report.getByRole("heading", { level: 2 }).allTextContents();
  expect(headings).toEqual([
    "The headline",
    "Where you stand",
    "Findings",
    "Your playbook",
    "Next 100 trades",
    "What we're not sure about yet",
  ]);
  // The footer is the last thing in the report.
  expect((await report.innerText()).trim().endsWith("Not investment advice.")).toBe(true);
  await expect(report.getByText("Strong", { exact: true })).toBeVisible();
  await expect(report.getByText("Worth testing", { exact: true })).toBeVisible();
  await expect(report.locator('[data-section="where-you-stand"]').getByText("41.7%", { exact: true })).toBeVisible();
  const adopt = report.getByRole("checkbox", { name: "Adopt: At most 2 trades a day" });
  await adopt.check();
  await expect(adopt).toBeChecked();
  const winRate = report.getByRole("row", { name: /Win rate/ });
  await expect(winRate).toBeVisible();
  // Baseline and next-100 target, as the engine wrote them.
  await expect(winRate.getByRole("cell", { name: "41.7%", exact: true })).toBeVisible();
  await expect(winRate.getByRole("cell", { name: "45.0%", exact: true })).toBeVisible();

  const other = await (await browser.newContext()).newPage();
  await signIn(other, `${user}-other`);
  const res = await other.goto(`/reports/${ready.id}`);
  expect(res?.status()).toBe(404);
  await expect(other.getByText(READY_REPORT.headline)).toHaveCount(0);
  const pdf = await other.request.get(`/api/reports/${ready.id}/pdf`);
  expect(pdf.status()).toBe(404);
});

test("a held report shows the manual-check sentence and no numbers", async ({ page }) => {
  const user = `e2e-held-${Date.now()}`;
  const { held } = await seedUser(user);
  await signIn(page, user);
  await page.goto(`/reports/${held.id}`);
  await expect(page.getByText(HELD_MESSAGE)).toBeVisible();
  const main = await page.getByRole("main").innerText();
  expect(main).not.toMatch(/[0-9]/);
  await expect(page.getByRole("link", { name: "Download PDF" })).toHaveCount(0);
});

test("a pending report refreshes itself until it is ready", async ({ page }) => {
  const user = `e2e-pending-${Date.now()}`;
  const { trader } = await seedUser(user);
  const pending = await seedReport(db, wrapper, trader.id, "pending");
  await signIn(page, user);
  await page.goto(`/reports/${pending.id}`);
  await expect(page.getByText("being written")).toBeVisible();
  // The worker finishes: copy a ready report's envelopes onto the pending row.
  const ready = await seedReport(db, wrapper, trader.id, "ready");
  await db.$client.query(
    "UPDATE reports SET status = 'ready', report_enc = $2, engine_result_enc = $3 WHERE id = $1",
    [pending.id, ready.reportEnc, ready.engineResultEnc],
  );
  await expect(page.getByText(READY_REPORT.headline)).toBeVisible({ timeout: 20_000 });
});

test("the PDF holds the headline and the footer", async ({ page }) => {
  test.setTimeout(120_000);
  const user = `e2e-pdf-${Date.now()}`;
  const { ready } = await seedUser(user);
  await signIn(page, user);
  const res = await page.request.get(`/api/reports/${ready.id}/pdf`, { timeout: 90_000 });
  expect(res.status()).toBe(200);
  expect(res.headers()["content-type"]).toBe("application/pdf");
  const body = await res.body();
  expect(body.subarray(0, 5).toString("latin1")).toBe("%PDF-");
  const { text } = await extractText(await getDocumentProxy(new Uint8Array(body)), { mergePages: true });
  const flat = text.replace(/\s+/g, " ");
  expect(flat).toContain("Your third trade of the day and later cost you");
  expect(flat).toContain("Not investment advice.");
  // Print hides the app chrome and the controls.
  expect(flat).not.toContain("Create share link");
  expect(flat).not.toContain("Delete data");
});

test("Download PDF stays on the report page; a share link can be made right after", async ({ page }) => {
  test.setTimeout(120_000);
  const user = `e2e-pdf-share-${Date.now()}`;
  const { ready } = await seedUser(user);
  await signIn(page, user);
  await page.goto(`/reports/${ready.id}`);
  const reportUrl = page.url();
  // A signed amount never wraps away from its sign ("netted −" / "$412").
  const net = page.getByRole("region", { name: "Where you stand" }).locator(".amount", { hasText: "\u2212$412" });
  await expect(net).toHaveCSS("white-space", "nowrap");

  const downloading = page.waitForEvent("download", { timeout: 90_000 });
  await page.getByRole("link", { name: "Download PDF" }).click();
  const download = await downloading;
  expect(download.suggestedFilename()).toMatch(/^trading-report-[0-9a-f]{8}\.pdf$/);
  expect(await download.failure()).toBeNull();
  // The address stays on the report, so the share form's action posts here, not to the PDF route.
  expect(page.url()).toBe(reportUrl);

  // No reload in between.
  const share = page.getByRole("region", { name: "Share" });
  await share.getByRole("button", { name: "Create share link" }).click();
  await expect(share.getByLabel("New share link")).toHaveValue(/\/s\/[A-Za-z0-9_-]{43}$/, { timeout: 30_000 });
  await expect(share.getByRole("alert")).toHaveCount(0);
  expect(page.url()).toBe(reportUrl);
});

test("share link: created once, opens read-only for anyone, 404 once revoked", async ({ page, browser }) => {
  const user = `e2e-share-${Date.now()}`;
  const { ready } = await seedUser(user);
  await signIn(page, user);
  await page.goto(`/reports/${ready.id}`);
  await page.getByRole("button", { name: "Create share link" }).click();
  const link = await page.getByLabel("New share link").inputValue();
  expect(link).toMatch(/\/s\/[A-Za-z0-9_-]{43}$/);

  // A stranger with no account sees the report, read-only.
  const stranger = await (await browser.newContext()).newPage();
  const ok = await stranger.goto(link);
  expect(ok?.status()).toBe(200);
  await expect(stranger.getByText(READY_REPORT.headline)).toBeVisible();
  await expect(stranger.getByRole("checkbox")).toHaveCount(0);
  await expect(stranger.getByText("SIM-ACCT-1")).toHaveCount(0);
  await expect(stranger.getByText("Not investment advice.")).toBeVisible();

  // The token is shown once: a reload lists the link but not the token.
  await page.reload();
  await expect(page.getByLabel("New share link")).toHaveCount(0);
  // Two live links: the seeded one and the new one (newest first).
  const active = page.getByRole("list", { name: "Active share links" });
  await expect(active.getByRole("listitem")).toHaveCount(2);
  await active.getByRole("listitem").first().getByRole("button", { name: "Revoke" }).click();
  await expect(active.getByRole("listitem")).toHaveCount(1);

  const gone = await stranger.goto(link);
  expect(gone?.status()).toBe(404);
  await expect(stranger.getByText(READY_REPORT.headline)).toHaveCount(0);
  const unknown = await stranger.goto(`/s/${"A".repeat(43)}`);
  expect(unknown?.status()).toBe(404);
});

test("delete all data: confirmation, then every row gone and the user signed out", async ({ page }) => {
  const user = `e2e-delete-${Date.now()}`;
  const victim = await seedUser(user);
  const bystander = await seedUser(`${user}-bystander`);
  const ids = async (traderId: string) =>
    (await db.$client.query<{ id: string }>("SELECT id FROM reports WHERE trader_id = $1", [traderId])).rows.map((r) => r.id);
  const victimReports = await ids(victim.trader.id);
  const bystanderReports = await ids(bystander.trader.id);
  const bystanderBefore = await countTraderRows(db, bystander.trader.id, bystanderReports);

  await signIn(page, user);
  await page.goto("/settings/delete");
  const form = page.getByRole("form", { name: "Delete all data" });
  await form.getByLabel(/Type DELETE to confirm/).fill("delete");
  await form.getByRole("button", { name: "Delete everything" }).click();
  await expect(form.getByRole("alert")).toContainText("Type DELETE");
  expect(Object.values(await countTraderRows(db, victim.trader.id, victimReports)).every((n) => n > 0)).toBe(true);

  await form.getByLabel(/Type DELETE to confirm/).fill("DELETE");
  await form.getByRole("button", { name: "Delete everything" }).click();
  await expect(page).toHaveURL(/\/deleted$/);
  await expect(page.getByRole("heading", { name: "Your data has been deleted" })).toBeVisible();

  for (const [table, n] of Object.entries(await countTraderRows(db, victim.trader.id, victimReports))) {
    expect(n, table).toBe(0);
  }
  expect(await countTraderRows(db, bystander.trader.id, bystanderReports)).toEqual(bystanderBefore);
  const { rows } = await db.$client.query("SELECT 1 FROM traders WHERE clerk_user_id = $1", [`test_${user}`]);
  expect(rows).toHaveLength(0);

  // Signed out: the app sends them to sign-in, and the shared link is dead.
  await page.goto(`/reports/${victim.ready.id}`);
  await expect(page).toHaveURL(/\/sign-in/);
  const dead = await page.goto(`/s/${victim.token}`);
  expect(dead?.status()).toBe(404);
});
