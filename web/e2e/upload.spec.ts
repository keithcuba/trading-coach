import path from "node:path";
import { expect, test, type Page } from "@playwright/test";
import { createDb, type Db } from "../db";
import { e2eDatabaseUrl } from "./env";

// Runs against the real Python worker (started by e2e/serve.ts) on the e2e database.
// Fixtures are synthetic: e2e/fixtures/*.csv.
const fixture = (name: string) => path.join(import.meta.dirname, "fixtures", name);

let db: Db;
let close: () => Promise<void>;
test.beforeAll(() => {
  ({ db, close } = createDb(e2eDatabaseUrl()));
});
test.afterAll(async () => {
  await close();
});

/** The uploads rows of the test-provider user `user` (clerk id `test_<user>`). */
async function uploadsOf(user: string) {
  const { rows } = await db.$client.query<{ source_tz: string; platform: string; status: string }>(
    `SELECT u.source_tz, u.platform, u.status FROM uploads u JOIN traders t ON t.id = u.trader_id WHERE t.clerk_user_id = $1`,
    [`test_${user}`],
  );
  return rows;
}

async function signIn(page: Page, userId: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Test user id").fill(userId);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/settings\/accounts$/);
}

async function choose(page: Page, file: string) {
  await page.goto("/upload");
  await page.getByLabel("Fills export (CSV)").setInputFiles(fixture(file));
  await page.getByRole("button", { name: "Preview" }).click();
}

test("upload requires sign-in", async ({ page }) => {
  await page.goto("/upload");
  await expect(page).toHaveURL(/\/sign-in\?redirect_url=%2Fupload/);
});

test("Tradovate export: preview numbers match the engine CLI; confirm asks about new accounts, then queues the report", async ({
  page,
}) => {
  await signIn(page, `e2e-upload-${Date.now()}`);
  // The profile's default commission prefills the new-account forms.
  await page.goto("/settings/profile");
  const profile = page.getByRole("form", { name: "Profile" });
  await profile.getByLabel("Default commission per side").fill("0.395");
  await profile.getByRole("button", { name: "Save profile" }).click();
  await expect(profile.getByRole("status")).toContainText("Saved");

  await choose(page, "tradovate-synthetic.csv");
  const preview = page.getByRole("region", { name: "Preview" });
  // `coach-engine analyze e2e/fixtures/tradovate-synthetic.csv --platform tradovate --commission 0.35`
  // gives meta.n_trades 4, date_from 2026-03-02, date_to 2026-03-06, roots MES, MNQ, one open
  // position (long 1 MES 2026-03) and a warning for one unreadable row. 10 rows - 1 unreadable = 9 fills.
  await expect(preview.getByTestId("fills-trades")).toHaveText("9 fills → 4 trades");
  await expect(preview.getByTestId("date-range")).toHaveText("2026-03-02 to 2026-03-06");
  await expect(preview.getByTestId("roots")).toHaveText("MES, MNQ");
  await expect(preview.getByTestId("unreadable")).toContainText("tradovate-synthetic.csv: 1 row (row 5)");
  await expect(preview.getByTestId("open-positions")).toContainText("long 1 MES 2026-03 in SYN-SIM-1, open since 2026-03-06 09:31:00 ET");
  await expect(preview.getByTestId("accounts")).toHaveText("SYN-EVAL-2 (new), SYN-SIM-1 (new)");
  // Tradovate's default zone (its timestamps are UTC); no cluster warning. The file
  // carries its own zone, so there is nothing to choose.
  await expect(preview.getByLabel("Source time zone")).toHaveValue("UTC");
  await expect(preview.getByLabel("Source time zone")).toBeDisabled();
  await expect(preview).toContainText("This export carries its own time zone");
  await expect(preview.getByTestId("tz-warning")).toHaveCount(0);

  await preview.getByRole("button", { name: "Confirm and analyze" }).click();
  const accounts = page.getByRole("form", { name: "New accounts" });
  const evalAcct = accounts.getByRole("group", { name: "SYN-EVAL-2" });
  const simAcct = accounts.getByRole("group", { name: "SYN-SIM-1" });
  await expect(evalAcct.getByLabel("Commission per side")).toHaveValue("0.395");
  await expect(simAcct.getByLabel("Commission per side")).toHaveValue("0.395");

  // A limit without a type is refused, and what was typed survives.
  await evalAcct.getByLabel("Type", { exact: true }).selectOption("eval");
  await evalAcct.getByLabel("Drawdown limit").fill("2,000");
  await simAcct.getByLabel("Type", { exact: true }).selectOption("sim");
  await accounts.getByRole("button", { name: "Save accounts and analyze" }).click();
  await expect(accounts.getByRole("alert")).toBeVisible();
  await expect(evalAcct).toContainText("Choose a drawdown type");
  await expect(evalAcct.getByLabel("Drawdown limit")).toHaveValue("2,000");
  await expect(evalAcct.getByLabel("Type", { exact: true })).toHaveValue("eval");

  await evalAcct.getByLabel("Drawdown type").selectOption("eod");
  await accounts.getByRole("button", { name: "Save accounts and analyze" }).click();
  await expect(page).toHaveURL(/\/reports\/[0-9a-f-]{36}$/);

  // The accounts were saved for this trader.
  await page.goto("/settings/accounts");
  const saved = page.getByRole("form", { name: "Account SYN-EVAL-2" });
  await expect(saved.getByLabel("Type", { exact: true })).toHaveValue("eval");
  await expect(saved.getByLabel("Drawdown limit")).toHaveValue("2000.00");
  await expect(saved.getByLabel("Drawdown type")).toHaveValue("eod");
  await expect(page.getByRole("form", { name: "Account SYN-SIM-1" }).getByLabel("Type", { exact: true })).toHaveValue("sim");
});

test("unknown CSV: column mapper, saved mapping gives a preview; CT re-preview clears the time-zone warning", async ({ page }) => {
  const user = `e2e-mapper-${Date.now()}`;
  await signIn(page, user);
  await choose(page, "unknown-central.csv");

  const mapper = page.getByRole("form", { name: "Column mapping" });
  await expect(mapper).toBeVisible();
  // Saving with a column missing shows errors and saves nothing.
  await mapper.getByLabel("Mapping name").fill("Synthetic broker");
  await mapper.getByRole("button", { name: "Save mapping and preview" }).click();
  await expect(mapper.getByRole("alert")).toBeVisible();
  await expect(mapper).toContainText("Choose the column for account.");

  await mapper.getByLabel("Account").selectOption("Acct");
  await mapper.getByLabel("Symbol / contract").selectOption("Instrument");
  await mapper.getByLabel("Side (buy or sell)").selectOption("Action");
  await mapper.getByLabel("Quantity").selectOption("Qty");
  await mapper.getByLabel("Fill price").selectOption("Px");
  await mapper.getByLabel("Time", { exact: true }).selectOption("When");
  await mapper.getByLabel("Commission").selectOption("Fee");
  await mapper.getByLabel("Fill id").selectOption("Ref");
  await expect(mapper.getByLabel("Time format")).toHaveValue("%m/%d/%Y %H:%M:%S");
  await mapper.getByLabel("Buy words").fill("BOT");
  await mapper.getByLabel("Sell words").fill("SLD");
  await mapper.getByRole("button", { name: "Save mapping and preview" }).click();

  const preview = page.getByRole("region", { name: "Preview" });
  await expect(preview.getByTestId("fills-trades")).toHaveText("14 fills → 7 trades");
  await expect(preview.getByTestId("date-range")).toHaveText("2026-03-02 to 2026-03-10");
  await expect(preview.getByTestId("roots")).toHaveText("MES");
  await expect(preview.getByTestId("unreadable")).toHaveText("None");
  await expect(preview.getByTestId("open-positions")).toHaveText("None");
  // A mapped file is read as Eastern by default; its first entries bunch before the open.
  await expect(preview.getByLabel("Source time zone")).toHaveValue("America/New_York");
  await expect(preview.getByTestId("tz-warning")).toContainText("hour before the 09:30 ET open");
  await expect(preview).toContainText("2026-03-02 08:35:05 ET");
  await expect(page.getByLabel("Platform")).toHaveValue(/^map:/);

  await preview.getByLabel("Source time zone").selectOption("America/Chicago");
  await expect(preview.getByTestId("tz-warning")).toHaveCount(0);
  await expect(preview).toContainText("2026-03-02 09:35:05 ET");
  await expect(preview.getByTestId("fills-trades")).toHaveText("14 fills → 7 trades");
  await expect(preview.getByLabel("Source time zone")).toHaveValue("America/Chicago");
  await expect(preview.getByLabel("Source time zone")).toBeEnabled();

  // Confirming stores the zone the trader previewed (the account is new, so the flow asks about it).
  await preview.getByRole("button", { name: "Confirm and analyze" }).click();
  await expect(page.getByRole("form", { name: "New accounts" })).toBeVisible();
  expect(await uploadsOf(user)).toEqual([{ source_tz: "America/Chicago", platform: "mapped", status: "pending" }]);

  // Next time the saved mapping is offered: in the platform list, and when the file isn't recognised.
  await page.goto("/upload");
  await expect(page.getByLabel("Platform").locator("option", { hasText: "Saved mapping: Synthetic broker" })).toHaveCount(1);
  await choose(page, "unknown-central.csv");
  await page.getByRole("region", { name: "Column mapper" }).getByRole("button", { name: "Synthetic broker" }).click();
  await expect(page.getByRole("region", { name: "Preview" }).getByTestId("fills-trades")).toHaveText("14 fills → 7 trades");
});

test("a file that isn't a CSV is refused before anything is sent", async ({ page }) => {
  await signIn(page, `e2e-badfile-${Date.now()}`);
  await page.goto("/upload");
  await page.getByLabel("Fills export (CSV)").setInputFiles({
    name: "APEX-123456 statement.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4"),
  });
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("File 1 isn't a .csv file. Export your fills as CSV.");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("region", { name: "Preview" })).toHaveCount(0);
  await expect(page.getByRole("main").getByRole("alert")).not.toContainText("APEX");
});
