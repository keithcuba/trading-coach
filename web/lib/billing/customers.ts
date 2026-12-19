/**
 * Ending a trader's billing in Stripe: delete-all (spec §8.7) and webhook
 * events that name a trader who no longer exists. Deleting a customer cancels
 * its subscriptions at once; Stripe keeps its own records of past payments, as
 * it must. "Already gone" counts as done everywhere, so every step can be
 * retried.
 */
import type Stripe from "stripe";
import { stripeKeyConfig } from "./config";

/**
 * Set on Checkout sessions (and their subscriptions) when Checkout makes the
 * customer, i.e. we passed none: that customer belongs to this checkout alone,
 * so it is ours to delete if the trader is gone.
 */
export const NEW_CUSTOMER_KEY = "new_customer";

/** Set on every Checkout session and subscription: BILLING_DEPLOYMENT_ID of the deployment that made it. */
export const DEPLOYMENT_KEY = "deployment_id";

/** Stripe can't be used at all (no secret key): nothing can be ended there. */
export class BillingNotConfiguredError extends Error {
  constructor() {
    super("Stripe is not configured; can't end the trader's billing");
    this.name = "BillingNotConfiguredError";
  }
}

export interface BillingCustomers {
  /** Delete the Stripe customer. Must succeed (or throw) for one that no longer exists too. */
  deleteCustomer(customerId: string): Promise<void>;
  /** Cancel the subscription now. Must succeed (or throw) for one already canceled or gone. */
  cancelSubscription(subscriptionId: string): Promise<void>;
  /**
   * Make a Checkout session unusable: expire it if still open; if it was
   * completed, cancel the subscription it made (and delete the customer it
   * made). Must succeed (or throw) for one already expired or gone.
   */
  closeCheckoutSession(sessionId: string): Promise<void>;
}

const isMissing = (e: unknown) => (e as { code?: string })?.code === "resource_missing";
const idOf = (v: string | { id: string } | null | undefined): string | null =>
  typeof v === "string" ? v : (v?.id ?? null);

export class StripeCustomers implements BillingCustomers {
  constructor(private readonly stripe: Pick<Stripe, "customers" | "subscriptions" | "checkout">) {}

  async deleteCustomer(customerId: string): Promise<void> {
    try {
      await this.stripe.customers.del(customerId);
    } catch (e) {
      if (isMissing(e)) return;
      throw e;
    }
  }

  async cancelSubscription(subscriptionId: string): Promise<void> {
    try {
      const sub = await this.stripe.subscriptions.retrieve(subscriptionId);
      if (sub.status === "canceled" || sub.status === "incomplete_expired") return;
      await this.stripe.subscriptions.cancel(subscriptionId);
    } catch (e) {
      if (isMissing(e)) return;
      throw e;
    }
  }

  async closeCheckoutSession(sessionId: string): Promise<void> {
    let session: Stripe.Checkout.Session;
    try {
      session = await this.stripe.checkout.sessions.retrieve(sessionId);
    } catch (e) {
      if (isMissing(e)) return;
      throw e;
    }
    if (session.status === "open") {
      try {
        await this.stripe.checkout.sessions.expire(sessionId);
        return;
      } catch (e) {
        // It may have been completed (or expired) in between: look again.
        session = await this.stripe.checkout.sessions.retrieve(sessionId);
        if (session.status === "open") throw e;
      }
    }
    if (session.status !== "complete") return;
    const subscriptionId = idOf(session.subscription);
    const customerId = idOf(session.customer);
    if (subscriptionId) await this.cancelSubscription(subscriptionId);
    if (customerId && session.metadata?.[NEW_CUSTOMER_KEY] === "true") await this.deleteCustomer(customerId);
  }
}

/**
 * The billing operations for this deployment. Without Stripe settings nothing
 * can be done in Stripe, so any operation throws: delete-all then refuses
 * (nothing is deleted) rather than leave a trader billed with no account. Only
 * reachable for a trader who has a Stripe customer or Checkout session, i.e.
 * if the keys were removed after traders started subscribing.
 */
export async function billingCustomers(): Promise<BillingCustomers> {
  // Only the API key: a deployment missing just the price or the deployment id can still end billing.
  const cfg = stripeKeyConfig();
  if (cfg) {
    const { getStripe } = await import("./stripe");
    return new StripeCustomers(getStripe(cfg));
  }
  return unconfiguredBilling;
}

const notConfigured = async () => {
  throw new BillingNotConfiguredError();
};
export const unconfiguredBilling: BillingCustomers = {
  deleteCustomer: notConfigured,
  cancelSubscription: notConfigured,
  closeCheckoutSession: notConfigured,
};
