import { expect, test } from "@playwright/test";

// The e2e server runs without Stripe settings (e2e/serve.ts): billing shows its
// "not configured" state and, outside production, uploads stay ungated.
test("billing page without Stripe settings says billing isn't set up, and uploads aren't gated", async ({ page }) => {
  await page.goto("/settings/billing");
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Test user id").fill(`e2e-billing-${Date.now()}`);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/settings\/billing$/);
  await expect(page.getByRole("heading", { name: "Billing" })).toBeVisible();
  await expect(page.getByTestId("billing-not-configured")).toContainText("Billing isn't set up yet.");
  await expect(page.getByRole("button", { name: "Subscribe" })).toHaveCount(0);

  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Upload" }).click();
  await expect(page.getByRole("heading", { name: "Upload fills" })).toBeVisible();
  await expect(page.getByRole("note")).toHaveCount(0);
});

test("the webhook refuses unsigned requests", async ({ request }) => {
  const res = await request.post("/api/stripe/webhook", { data: { type: "checkout.session.completed" } });
  // Not configured here: 503, so Stripe would retry. With settings a bad signature is 400 (route.test.ts).
  expect(res.status()).toBe(503);
});
