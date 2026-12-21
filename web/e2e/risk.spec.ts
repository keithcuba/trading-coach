import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, userId: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Test user id").fill(userId);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL((url) => !url.pathname.startsWith("/sign-in"));
}

test("risk plan: $200 is 4 points on 1 ES and 2 on 2, points keep the stop, and the plan persists", async ({ page }) => {
  await signIn(page, `e2e-risk-${Date.now()}`);
  await page.goto("/settings/risk");
  const form = page.getByRole("form", { name: "Risk plan" });
  const table = form.getByRole("table", { name: "Your plan on ES" });
  await expect(form.getByText("Enter your risk to see")).toBeVisible();

  await form.getByLabel("Risk per trade ($)").fill("$200");
  await form.getByRole("button", { name: "2R" }).click();
  const row = (n: number) => table.getByRole("row").nth(n);
  await expect(row(1).getByRole("cell")).toHaveText(["4 pt", "$200", "8 pt ($400)"]);
  await expect(row(2).getByRole("cell")).toHaveText(["2 pt", "$200", "4 pt ($400)"]);
  await form.getByRole("button", { name: "Save risk plan" }).click();
  await expect(form.getByRole("status")).toContainText("Saved");
  await page.reload();
  await expect(form.getByLabel("Risk per trade ($)")).toHaveValue("200");
  await expect(form.getByLabel("Target (R)", { exact: true })).toHaveValue("2");

  // Looking at points and saving a target only is refused, not a silent wipe of the $200.
  await form.getByLabel("Points", { exact: true }).check();
  await form.getByRole("button", { name: "Save risk plan" }).click();
  await expect(form.getByRole("alert")).toContainText("clear the target too");

  // Points: a mistake is explained and keeps what was typed; saving clears the dollars.
  await form.getByLabel("Points", { exact: true }).check();
  await form.getByLabel("Stop (points)").fill("four");
  await form.getByRole("button", { name: "Save risk plan" }).click();
  await expect(form.getByRole("alert")).toContainText("more than 0");
  await expect(form.getByLabel("Stop (points)")).toHaveValue("four");
  await form.getByLabel("Stop (points)").fill("4");
  await form.getByLabel("Target (R)", { exact: true }).fill("1.5");
  await expect(row(2).getByRole("cell")).toHaveText(["4 pt", "$400", "6 pt ($600)"]);
  await form.getByRole("button", { name: "Save risk plan" }).click();
  await expect(form.getByRole("status")).toContainText("Saved");
  await page.reload();
  await expect(form.getByLabel("Points", { exact: true })).toBeChecked();
  await expect(form.getByLabel("Stop (points)")).toHaveValue("4");
  await form.getByLabel("Dollars per trade").check();
  await expect(form.getByLabel("Risk per trade ($)")).toHaveValue("");
});
