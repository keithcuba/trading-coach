import { expect, test, type Page } from "@playwright/test";

// Signs in through the test auth provider (E2E_AUTH=1, never in production).
async function signIn(page: Page, userId: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Test user id").fill(userId);
  await page.getByRole("button", { name: "Sign in" }).click();
  // The sign-in action sets the cookie and redirects; wait for it before navigating on.
  await page.waitForURL((url) => !url.pathname.startsWith("/sign-in"));
}

async function addAccount(
  page: Page,
  a: { name: string; kind: string; commission: string; limit?: string; type?: string },
) {
  const form = page.getByRole("form", { name: "Add account" });
  await form.getByLabel("Account name").fill(a.name);
  await form.getByLabel("Type", { exact: true }).selectOption(a.kind);
  await form.getByLabel("Commission per side").fill(a.commission);
  if (a.limit) await form.getByLabel("Drawdown limit").fill(a.limit);
  if (a.type) await form.getByLabel("Drawdown type").selectOption(a.type);
  await form.getByRole("button", { name: "Add account" }).click();
  await expect(page.getByRole("form", { name: `Account ${a.name}` })).toBeVisible();
}

test("settings pages require sign-in, and sign-in returns to the page asked for", async ({ page }) => {
  await page.goto("/settings/profile");
  await expect(page).toHaveURL(/\/sign-in\?redirect_url=%2Fsettings%2Fprofile/);
  await page.getByLabel("Test user id").fill(`e2e-redirect-${Date.now()}`);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/settings\/profile$/);
  await expect(page.getByRole("heading", { name: "Profile", exact: true })).toBeVisible();
});

test("an off-site redirect_url is ignored", async ({ page }) => {
  await page.goto("/sign-in?redirect_url=https%3A%2F%2Fevil.example%2F");
  await page.getByLabel("Test user id").fill(`e2e-offsite-${Date.now()}`);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/127\.0\.0\.1:\d+\/settings\/accounts$/);
});

test("profile: time zone, platform and a default commission that prefills new accounts", async ({ page }) => {
  await signIn(page, `e2e-profile-${Date.now()}`);
  await page.goto("/settings/profile");
  const form = page.getByRole("form", { name: "Profile" });
  await expect(form.getByLabel("Time zone")).toHaveValue("America/New_York");
  await form.getByLabel("Time zone").selectOption("America/Chicago");
  await form.getByLabel("Broker / platform").selectOption("tradovate");
  await form.getByLabel("Default commission per side").fill("abc");
  await form.getByRole("button", { name: "Save profile" }).click();
  await expect(form.getByRole("alert")).toContainText("default commission");
  // What was typed survives the error.
  await expect(form.getByLabel("Time zone")).toHaveValue("America/Chicago");
  await expect(form.getByLabel("Broker / platform")).toHaveValue("tradovate");
  await form.getByLabel("Default commission per side").fill("0.395");
  await form.getByRole("button", { name: "Save profile" }).click();
  await expect(form.getByRole("status")).toContainText("Saved");

  await page.reload();
  await expect(form.getByLabel("Time zone")).toHaveValue("America/Chicago");
  await expect(form.getByLabel("Broker / platform")).toHaveValue("tradovate");
  await expect(form.getByLabel("Default commission per side")).toHaveValue("0.395");

  await page.goto("/settings/accounts");
  await expect(page.getByRole("form", { name: "Add account" }).getByLabel("Commission per side")).toHaveValue("0.395");
});

test("sign in, add accounts (an eval with a $2,000 EOD limit, a funded one), and the settings persist", async ({ page, browser }) => {
  const user = `e2e-${Date.now()}`;
  await signIn(page, user);
  await page.goto("/settings/accounts");
  await expect(page.getByRole("heading", { name: "Accounts", exact: true })).toBeVisible();
  await expect(page.getByText("No accounts yet")).toBeVisible();

  await addAccount(page, { name: "TV-SIM-1", kind: "sim", commission: "0.35" });
  await addAccount(page, { name: "APEX-EVAL-1", kind: "eval", commission: "0.39", limit: "2,000", type: "eod" });
  await addAccount(page, { name: "APEX-PA-1", kind: "funded", commission: "0.39", limit: "2500", type: "static" });

  // Validation errors are shown and nothing is saved.
  const add = page.getByRole("form", { name: "Add account" });
  await add.getByLabel("Account name").fill("BAD-1");
  await add.getByLabel("Type", { exact: true }).selectOption("funded");
  await add.getByLabel("Commission per side").fill("0.35");
  await add.getByLabel("Drawdown limit").fill("1500");
  await add.getByRole("button", { name: "Add account" }).click();
  await expect(add.getByRole("alert")).toContainText("Choose a drawdown type");
  await expect(add.getByLabel("Account name")).toHaveValue("BAD-1");
  await expect(add.getByLabel("Drawdown limit")).toHaveValue("1500");
  // A select keeps its choice too (React resets a form after its action).
  await expect(add.getByLabel("Type", { exact: true })).toHaveValue("funded");
  await expect(page.getByRole("form", { name: "Account BAD-1" })).toHaveCount(0);

  // A fresh session for the same trader sees the saved settings.
  const ctx = await browser.newContext();
  const fresh = await ctx.newPage();
  await signIn(fresh, user);
  await fresh.goto("/settings/accounts");
  const evalForm = fresh.getByRole("form", { name: "Account APEX-EVAL-1" });
  await expect(evalForm.getByLabel("Type", { exact: true })).toHaveValue("eval");
  await expect(evalForm.getByLabel("Commission per side")).toHaveValue("0.39");
  await expect(evalForm.getByLabel("Drawdown limit")).toHaveValue("2000.00");
  await expect(evalForm.getByLabel("Drawdown type")).toHaveValue("eod");
  const fundedForm = fresh.getByRole("form", { name: "Account APEX-PA-1" });
  await expect(fundedForm.getByLabel("Type", { exact: true })).toHaveValue("funded");
  await expect(fundedForm.getByLabel("Type", { exact: true }).locator("option:checked")).toHaveText("Prop funded");
  await expect(fundedForm.getByLabel("Drawdown type")).toHaveValue("static");
  const simForm = fresh.getByRole("form", { name: "Account TV-SIM-1" });
  await expect(simForm.getByLabel("Type", { exact: true })).toHaveValue("sim");
  await expect(simForm.getByLabel("Commission per side")).toHaveValue("0.35");
  await expect(simForm.getByLabel("Drawdown limit")).toHaveValue("");

  // Edit and delete also persist.
  await simForm.getByLabel("Commission per side").fill("0.25");
  await simForm.getByRole("button", { name: "Save" }).click();
  await expect(simForm.getByRole("status")).toContainText("Saved");
  fresh.once("dialog", (d) => d.accept());
  await evalForm.getByRole("button", { name: "Delete" }).click();
  await expect(evalForm).toHaveCount(0);
  await fresh.reload();
  await expect(fresh.getByRole("form", { name: "Account TV-SIM-1" }).getByLabel("Commission per side")).toHaveValue("0.25");
  await expect(fresh.getByRole("form", { name: "Account APEX-EVAL-1" })).toHaveCount(0);
  await ctx.close();

  // Another trader sees none of it.
  const other = await (await browser.newContext()).newPage();
  await signIn(other, `${user}-other`);
  await other.goto("/settings/accounts");
  await expect(other.getByText("No accounts yet")).toBeVisible();
});
