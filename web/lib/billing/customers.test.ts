import { afterEach, describe, expect, it, vi } from "vitest";
import { BillingNotConfiguredError, StripeCustomers, billingCustomers, unconfiguredBilling } from "./customers";

const missing = () => Object.assign(new Error("No such resource"), { code: "resource_missing" });

const fakeStripe = () => ({
  customers: { del: vi.fn().mockResolvedValue({ deleted: true }) },
  subscriptions: {
    retrieve: vi.fn().mockResolvedValue({ status: "active" }),
    cancel: vi.fn().mockResolvedValue({ status: "canceled" }),
  },
  checkout: { sessions: { retrieve: vi.fn(), expire: vi.fn().mockResolvedValue({ status: "expired" }) } },
});

describe("StripeCustomers", () => {
  it("deletes the customer, and treats one already gone as deleted", async () => {
    const stripe = fakeStripe();
    const c = new StripeCustomers(stripe as never);
    await c.deleteCustomer("cus_1");
    expect(stripe.customers.del).toHaveBeenCalledWith("cus_1");
    stripe.customers.del.mockRejectedValueOnce(missing());
    await expect(c.deleteCustomer("cus_gone")).resolves.toBeUndefined();
    stripe.customers.del.mockRejectedValueOnce(new Error("stripe down"));
    await expect(c.deleteCustomer("cus_2")).rejects.toThrow("stripe down");
  });

  it("cancels a subscription, skipping one already ended or gone", async () => {
    const stripe = fakeStripe();
    const c = new StripeCustomers(stripe as never);
    await c.cancelSubscription("sub_1");
    expect(stripe.subscriptions.cancel).toHaveBeenCalledWith("sub_1");
    stripe.subscriptions.retrieve.mockResolvedValueOnce({ status: "canceled" });
    await c.cancelSubscription("sub_2");
    stripe.subscriptions.retrieve.mockRejectedValueOnce(missing());
    await c.cancelSubscription("sub_3");
    expect(stripe.subscriptions.cancel).toHaveBeenCalledTimes(1);
    stripe.subscriptions.cancel.mockRejectedValueOnce(new Error("stripe down"));
    await expect(c.cancelSubscription("sub_4")).rejects.toThrow("stripe down");
  });

  it("expires an open Checkout session so it can't be completed", async () => {
    const stripe = fakeStripe();
    stripe.checkout.sessions.retrieve.mockResolvedValue({ status: "open" });
    await new StripeCustomers(stripe as never).closeCheckoutSession("cs_1");
    expect(stripe.checkout.sessions.expire).toHaveBeenCalledWith("cs_1");
    expect(stripe.subscriptions.cancel).not.toHaveBeenCalled();
  });

  it("ends what a completed session made: its subscription, and the customer if Checkout made it", async () => {
    const stripe = fakeStripe();
    stripe.checkout.sessions.retrieve.mockResolvedValue({
      status: "complete",
      subscription: "sub_9",
      customer: "cus_9",
      metadata: { trader_id: "t", new_customer: "true" },
    });
    await new StripeCustomers(stripe as never).closeCheckoutSession("cs_2");
    expect(stripe.checkout.sessions.expire).not.toHaveBeenCalled();
    expect(stripe.subscriptions.cancel).toHaveBeenCalledWith("sub_9");
    expect(stripe.customers.del).toHaveBeenCalledWith("cus_9");

    // A session that reused a stored customer leaves the customer alone.
    stripe.customers.del.mockClear();
    stripe.checkout.sessions.retrieve.mockResolvedValue({ status: "complete", subscription: "sub_8", customer: "cus_8", metadata: {} });
    await new StripeCustomers(stripe as never).closeCheckoutSession("cs_3");
    expect(stripe.subscriptions.cancel).toHaveBeenCalledWith("sub_8");
    expect(stripe.customers.del).not.toHaveBeenCalled();
  });

  it("handles a session completed while being expired, and sessions already expired or gone", async () => {
    const stripe = fakeStripe();
    stripe.checkout.sessions.retrieve
      .mockResolvedValueOnce({ status: "open" })
      .mockResolvedValueOnce({ status: "complete", subscription: "sub_r", customer: "cus_r", metadata: {} });
    stripe.checkout.sessions.expire.mockRejectedValueOnce(new Error("only open sessions can be expired"));
    const c = new StripeCustomers(stripe as never);
    await c.closeCheckoutSession("cs_race");
    expect(stripe.subscriptions.cancel).toHaveBeenCalledWith("sub_r");

    stripe.checkout.sessions.retrieve.mockResolvedValueOnce({ status: "expired" });
    await c.closeCheckoutSession("cs_old");
    stripe.checkout.sessions.retrieve.mockRejectedValueOnce(missing());
    await c.closeCheckoutSession("cs_gone");

    stripe.checkout.sessions.retrieve.mockResolvedValue({ status: "open" });
    stripe.checkout.sessions.expire.mockRejectedValueOnce(new Error("stripe down"));
    await expect(c.closeCheckoutSession("cs_down")).rejects.toThrow("stripe down");
  });
});

describe("without Stripe settings", () => {
  it("refuses every operation, so delete-all keeps the trader rather than leave them billed", async () => {
    await expect(unconfiguredBilling.deleteCustomer("cus_1")).rejects.toThrow(/not configured/);
    await expect(unconfiguredBilling.cancelSubscription("sub_1")).rejects.toThrow(/not configured/);
    await expect(unconfiguredBilling.closeCheckoutSession("cs_1")).rejects.toThrow(/not configured/);
  });

  it("throws a recognizable error, so the delete page can say so", async () => {
    await expect(unconfiguredBilling.deleteCustomer("cus_1")).rejects.toBeInstanceOf(BillingNotConfiguredError);
  });
});

describe("billingCustomers", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("needs only STRIPE_SECRET_KEY (not the price, webhook secret or deployment id)", async () => {
    for (const k of ["STRIPE_PRICE_ID", "STRIPE_WEBHOOK_SECRET", "BILLING_DEPLOYMENT_ID"]) vi.stubEnv(k, "");
    vi.stubEnv("STRIPE_SECRET_KEY", "sk_test_not_a_real_key");
    expect(await billingCustomers()).toBeInstanceOf(StripeCustomers);
    vi.stubEnv("STRIPE_SECRET_KEY", "");
    expect(await billingCustomers()).toBe(unconfiguredBilling);
  });
});
