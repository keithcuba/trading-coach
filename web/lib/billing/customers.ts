/**
 * Deleting a trader's Stripe customer (delete-all, spec §8.7). Deleting the
 * customer cancels its subscriptions at once; Stripe keeps its own records of
 * past payments, as it must.
 */
import type Stripe from "stripe";
import { stripeConfig } from "./config";

export interface BillingCustomers {
  /** Delete the Stripe customer. Must succeed (or throw) for one that no longer exists too. */
  deleteCustomer(customerId: string): Promise<void>;
}

export class StripeCustomers implements BillingCustomers {
  constructor(private readonly stripe: Pick<Stripe, "customers">) {}
  async deleteCustomer(customerId: string): Promise<void> {
    try {
      await this.stripe.customers.del(customerId);
    } catch (e) {
      // Already gone counts as deleted.
      if ((e as { code?: string })?.code === "resource_missing") return;
      throw e;
    }
  }
}

/**
 * The directory for this deployment. Without Stripe settings a stored customer
 * can't be deleted from here: delete-all goes ahead with the trader's data and
 * logs it. TODO(launch): an operator removes such customers in the Stripe
 * dashboard; only possible if keys were removed after traders subscribed.
 */
export async function billingCustomers(): Promise<BillingCustomers> {
  const cfg = stripeConfig();
  if (cfg) {
    const { getStripe } = await import("./stripe");
    return new StripeCustomers(getStripe(cfg));
  }
  return {
    async deleteCustomer() {
      console.warn("delete-all: Stripe is not configured; the trader's Stripe customer was left in Stripe");
    },
  };
}
