import { describe, expect, it } from "vitest";
import {
  PAST_DUE_GRACE_MS,
  billingEnforced,
  canAnalyze,
  missingStripeVars,
  planFromSubscription,
  stripeConfig,
  stripeKeyConfig,
  stripeWebhookConfig,
} from "./config";

const full = { STRIPE_SECRET_KEY: "sk_test_x", STRIPE_WEBHOOK_SECRET: "whsec_x", STRIPE_PRICE_ID: "price_x", BILLING_DEPLOYMENT_ID: "prod" };

describe("stripe config", () => {
  it("is read only from env and needs all three values", () => {
    expect(stripeConfig(full)).toEqual({ secretKey: "sk_test_x", webhookSecret: "whsec_x", priceId: "price_x", deploymentId: "prod" });
    expect(stripeConfig({})).toBeNull();
    expect(stripeConfig({ ...full, STRIPE_PRICE_ID: "" })).toBeNull();
    expect(stripeConfig({ ...full, BILLING_DEPLOYMENT_ID: "" })).toBeNull();
    expect(missingStripeVars({ STRIPE_SECRET_KEY: "sk_test_x" })).toEqual([
      "STRIPE_WEBHOOK_SECRET",
      "STRIPE_PRICE_ID",
      "BILLING_DEPLOYMENT_ID",
    ]);
    expect(missingStripeVars(full)).toEqual([]);
  });

  it("enforces subscriptions when Stripe is configured, and always in production (fail closed)", () => {
    expect(billingEnforced(full)).toBe(true);
    expect(billingEnforced({ NODE_ENV: "production" })).toBe(true);
    expect(billingEnforced({ VERCEL_ENV: "production" })).toBe(true);
    expect(billingEnforced({ NODE_ENV: "development" })).toBe(false);
    expect(billingEnforced({ NODE_ENV: "test" })).toBe(false);
  });

  it("lets a trader analyze uploads only with an active plan when enforced", () => {
    for (const status of ["free", "past_due", "canceled"] as const) {
      expect(canAnalyze({ planStatus: status }, full), status).toBe(false);
      expect(canAnalyze({ planStatus: status }, { NODE_ENV: "development" }), status).toBe(true);
    }
    expect(canAnalyze({ planStatus: "active" }, full)).toBe(true);
    expect(canAnalyze({ planStatus: "active" }, { NODE_ENV: "production" })).toBe(true);
  });

  it("blocks past_due at once: the grace period is a named constant, 0 for now", () => {
    expect(PAST_DUE_GRACE_MS).toBe(0);
    const justNow = new Date();
    expect(canAnalyze({ planStatus: "past_due", planPastDueAt: justNow }, full, justNow)).toBe(false);
  });

  it("the webhook needs only the API key and signing secret", () => {
    expect(stripeWebhookConfig({ ...full, STRIPE_PRICE_ID: "" })).toEqual({
      secretKey: "sk_test_x",
      webhookSecret: "whsec_x",
      deploymentId: "prod",
    });
    expect(stripeWebhookConfig({ STRIPE_SECRET_KEY: "sk_test_x" })).toBeNull();
    // Without a deployment id it can't tell its own events from another deployment's.
    expect(stripeWebhookConfig({ ...full, BILLING_DEPLOYMENT_ID: "" })).toBeNull();
  });

  it("ending billing (delete-all) needs only the API key", () => {
    expect(stripeKeyConfig({ STRIPE_SECRET_KEY: "sk_test_x" })).toEqual({ secretKey: "sk_test_x" });
    expect(stripeKeyConfig({ ...full, STRIPE_SECRET_KEY: "" })).toBeNull();
  });

  it("maps Stripe subscription statuses to plan statuses", () => {
    expect(planFromSubscription("active")).toBe("active");
    expect(planFromSubscription("trialing")).toBe("active");
    expect(planFromSubscription("past_due")).toBe("past_due");
    expect(planFromSubscription("unpaid")).toBe("past_due");
    expect(planFromSubscription("paused")).toBe("past_due");
    expect(planFromSubscription("canceled")).toBe("canceled");
    expect(planFromSubscription("incomplete_expired")).toBe("canceled");
    // Checkout hasn't finished the first payment yet: no change.
    expect(planFromSubscription("incomplete")).toBeNull();
  });
});
