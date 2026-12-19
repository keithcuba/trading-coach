import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, inject, it, vi } from "vitest";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import { TEST_STRIPE_ENV } from "@/test/stripe-fixtures";

const current: { trader: s.Trader | null; db: Db | null } = { trader: null, db: null };
vi.mock("@/lib/auth", () => ({
  requireTrader: async () => {
    if (!current.trader) throw new Error("NEXT_REDIRECT /sign-in");
    return current.trader;
  },
}));
vi.mock("@/db", async (orig) => ({ ...(await orig<typeof import("@/db")>()), getDb: () => current.db }));
vi.mock("next/navigation", () => ({
  redirect: (url: string) => {
    throw new Error(`REDIRECT ${url}`);
  },
}));
const stripe = {
  checkout: { sessions: { create: vi.fn(), retrieve: vi.fn() } },
  billingPortal: { sessions: { create: vi.fn() } },
};
vi.mock("@/lib/billing/stripe", () => ({ getStripe: () => stripe }));

const { startCheckout, openBillingPortal } = await import("./actions");

let close: () => Promise<void>;
beforeAll(() => {
  const made = createDb(inject("databaseUrl"));
  current.db = made.db;
  close = made.close;
});
afterAll(async () => {
  await close();
});
beforeEach(async () => {
  for (const [k, v] of Object.entries(TEST_STRIPE_ENV)) vi.stubEnv(k, v);
  vi.stubEnv("APP_ORIGIN", "https://app.example.test");
  stripe.checkout.sessions.create
    .mockReset()
    .mockResolvedValue({ id: "cs_test_1", url: "https://checkout.stripe.test/c/pay/cs_test_1" });
  stripe.checkout.sessions.retrieve.mockReset();
  stripe.billingPortal.sessions.create.mockReset().mockResolvedValue({ url: "https://billing.stripe.test/p/session/1" });
  [current.trader] = await current.db!.insert(s.traders).values({ clerkUserId: `user_co_${crypto.randomUUID()}` }).returning();
});
afterEach(() => {
  vi.unstubAllEnvs();
});

describe("startCheckout", () => {
  it("creates a subscription Checkout session for the configured price, tied to the trader server-side, and redirects to it", async () => {
    await expect(startCheckout()).rejects.toThrow("REDIRECT https://checkout.stripe.test/c/pay/cs_test_1");
    const [params] = stripe.checkout.sessions.create.mock.calls[0];
    const id = current.trader!.id;
    expect(params).toMatchObject({
      mode: "subscription",
      line_items: [{ price: "price_test_fixture", quantity: 1 }],
      client_reference_id: id,
      metadata: { trader_id: id, deployment_id: "test-deployment", new_customer: "true" },
      subscription_data: { metadata: { trader_id: id, deployment_id: "test-deployment", new_customer: "true" } },
      success_url: "https://app.example.test/settings/billing?checkout=success",
      cancel_url: "https://app.example.test/settings/billing?checkout=canceled",
    });
    expect(params.customer).toBeUndefined();
    // Stored, so delete-all can close it and a second press reuses it.
    const row = await current.db!.query.traders.findFirst({ where: (t, { eq }) => eq(t.id, id) });
    expect(row!.stripeCheckoutSessionId).toBe("cs_test_1");
  });

  it("reuses the trader's open session instead of starting a second subscription", async () => {
    current.trader = { ...current.trader!, stripeCheckoutSessionId: "cs_open" };
    stripe.checkout.sessions.retrieve.mockResolvedValue({ id: "cs_open", status: "open", url: "https://checkout.stripe.test/c/pay/cs_open" });
    await expect(startCheckout()).rejects.toThrow("REDIRECT https://checkout.stripe.test/c/pay/cs_open");
    expect(stripe.checkout.sessions.retrieve).toHaveBeenCalledWith("cs_open");
    expect(stripe.checkout.sessions.create).not.toHaveBeenCalled();
  });

  it("sends the trader back to wait when their session is paid but the webhook hasn't landed", async () => {
    current.trader = { ...current.trader!, stripeCheckoutSessionId: "cs_paid" };
    stripe.checkout.sessions.retrieve.mockResolvedValue({ id: "cs_paid", status: "complete", subscription: "sub_new" });
    await expect(startCheckout()).rejects.toThrow("REDIRECT /settings/billing?checkout=success");
    expect(stripe.checkout.sessions.create).not.toHaveBeenCalled();
  });

  it("starts a new session after an expired one, or once the last one's subscription was applied (resubscribing)", async () => {
    current.trader = { ...current.trader!, stripeCheckoutSessionId: "cs_old" };
    stripe.checkout.sessions.retrieve.mockResolvedValue({ id: "cs_old", status: "expired" });
    await expect(startCheckout()).rejects.toThrow("REDIRECT https://checkout.stripe.test/c/pay/cs_test_1");
    current.trader = { ...current.trader!, planStatus: "canceled", stripeSubscriptionId: "sub_ended", stripeCustomerId: "cus_c" };
    stripe.checkout.sessions.retrieve.mockResolvedValue({ id: "cs_old", status: "complete", subscription: "sub_ended" });
    await expect(startCheckout()).rejects.toThrow("REDIRECT https://checkout.stripe.test/c/pay/cs_test_1");
    expect(stripe.checkout.sessions.create).toHaveBeenCalledTimes(2);
    // A stored customer is reused, so it isn't marked as made by Checkout.
    expect(stripe.checkout.sessions.create.mock.calls[1][0].metadata).toEqual({ trader_id: current.trader!.id, deployment_id: "test-deployment" });
  });

  it("reuses the trader's Stripe customer", async () => {
    current.trader = { ...current.trader!, stripeCustomerId: "cus_existing" };
    await expect(startCheckout()).rejects.toThrow(/REDIRECT/);
    expect(stripe.checkout.sessions.create.mock.calls[0][0].customer).toBe("cus_existing");
  });

  it("doesn't start a second subscription for an active trader", async () => {
    current.trader = { ...current.trader!, planStatus: "active", stripeCustomerId: "cus_x" };
    await expect(startCheckout()).rejects.toThrow("REDIRECT /settings/billing");
    expect(stripe.checkout.sessions.create).not.toHaveBeenCalled();
  });

  it("returns an error and calls nothing when Stripe isn't configured", async () => {
    vi.stubEnv("STRIPE_SECRET_KEY", "");
    expect(await startCheckout()).toEqual({ error: "Billing isn't set up yet." });
    expect(stripe.checkout.sessions.create).not.toHaveBeenCalled();
  });

  it("returns an error when Stripe fails", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    stripe.checkout.sessions.create.mockRejectedValue(new Error("stripe down"));
    expect(await startCheckout()).toEqual({ error: "Couldn't reach the payment provider. Please try again." });
  });

  it("refuses a signed-out caller", async () => {
    current.trader = null;
    await expect(startCheckout()).rejects.toThrow(/sign-in/);
  });
});

describe("openBillingPortal", () => {
  it("opens Stripe's billing portal for the trader's own customer", async () => {
    current.trader = { ...current.trader!, stripeCustomerId: "cus_mine" };
    await expect(openBillingPortal()).rejects.toThrow("REDIRECT https://billing.stripe.test/p/session/1");
    expect(stripe.billingPortal.sessions.create).toHaveBeenCalledWith({
      customer: "cus_mine",
      return_url: "https://app.example.test/settings/billing",
    });
  });

  it("needs a Stripe customer", async () => {
    expect(await openBillingPortal()).toEqual({ error: "There's no subscription to manage yet." });
    expect(stripe.billingPortal.sessions.create).not.toHaveBeenCalled();
  });
});
