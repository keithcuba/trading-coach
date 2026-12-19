"use server";

import { eq } from "drizzle-orm";
import { redirect } from "next/navigation";
import type Stripe from "stripe";
import { getDb } from "@/db";
import { traders } from "@/db/schema";
import { requireTrader } from "@/lib/auth";
import { stripeConfig } from "@/lib/billing/config";
import { DEPLOYMENT_KEY, NEW_CUSTOMER_KEY } from "@/lib/billing/customers";
import { getStripe } from "@/lib/billing/stripe";
import { appOrigin } from "@/lib/pdf";

export type BillingState = { error?: string };

const NOT_CONFIGURED = "Billing isn't set up yet.";
const STRIPE_FAILED = "Couldn't reach the payment provider. Please try again.";

// Return URLs use APP_ORIGIN, never an origin taken from the request.
const billingUrl = (query = "") => `${appOrigin()}/settings/billing${query}`;

/**
 * Send the trader to Stripe Checkout for the configured price. The session
 * names the trader only through ids set here (client_reference_id and
 * metadata), which the webhook trusts once Stripe has signed them; the plan
 * itself changes only when that webhook arrives.
 *
 * One subscription at a time: the trader's last session (stored on their row)
 * is reused while it is open, so a second tab or a second press doesn't start
 * another; one that completed but whose webhook hasn't landed yet sends the
 * trader back to wait. The stored id also lets delete-all close the session.
 */
export async function startCheckout(): Promise<BillingState> {
  const trader = await requireTrader();
  const cfg = stripeConfig();
  if (!cfg) return { error: NOT_CONFIGURED };
  if (trader.planStatus === "active") redirect("/settings/billing");
  const stripe = getStripe(cfg);
  let url: string | null;
  try {
    const previous = await lastSession(stripe, trader.stripeCheckoutSessionId);
    if (previous?.status === "complete" && idOf(previous.subscription) !== trader.stripeSubscriptionId) {
      url = null;
    } else if (previous?.status === "open" && previous.url) {
      url = previous.url;
    } else {
      const newCustomer = !trader.stripeCustomerId;
      const marks = { trader_id: trader.id, [DEPLOYMENT_KEY]: cfg.deploymentId, ...(newCustomer ? { [NEW_CUSTOMER_KEY]: "true" } : {}) };
      const session = await stripe.checkout.sessions.create({
        mode: "subscription",
        line_items: [{ price: cfg.priceId, quantity: 1 }],
        client_reference_id: trader.id,
        metadata: marks,
        subscription_data: { metadata: marks },
        ...(trader.stripeCustomerId ? { customer: trader.stripeCustomerId } : {}),
        success_url: billingUrl("?checkout=success"),
        cancel_url: billingUrl("?checkout=canceled"),
      });
      await getDb().update(traders).set({ stripeCheckoutSessionId: session.id }).where(eq(traders.id, trader.id));
      if (!session.url) return { error: STRIPE_FAILED };
      url = session.url;
    }
  } catch (e) {
    console.error("checkout: could not create a session:", (e as Error).name);
    return { error: STRIPE_FAILED };
  }
  // Paid already; the plan changes when Stripe's webhook arrives.
  if (url === null) redirect("/settings/billing?checkout=success");
  redirect(url);
}

const idOf = (v: string | { id: string } | null | undefined): string | null =>
  typeof v === "string" ? v : (v?.id ?? null);

/** The trader's stored Checkout session, or null if none (or Stripe no longer has it). */
async function lastSession(stripe: Stripe, id: string | null): Promise<Stripe.Checkout.Session | null> {
  if (!id) return null;
  try {
    return await stripe.checkout.sessions.retrieve(id);
  } catch (e) {
    if ((e as { code?: string })?.code === "resource_missing") return null;
    throw e;
  }
}

/** Stripe's billing portal (update the card, cancel) for the trader's own customer. */
export async function openBillingPortal(): Promise<BillingState> {
  const trader = await requireTrader();
  const cfg = stripeConfig();
  if (!cfg) return { error: NOT_CONFIGURED };
  if (!trader.stripeCustomerId) return { error: "There's no subscription to manage yet." };
  let url: string;
  try {
    const session = await getStripe(cfg).billingPortal.sessions.create({
      customer: trader.stripeCustomerId,
      return_url: billingUrl(),
    });
    url = session.url;
  } catch (e) {
    console.error("billing portal: could not create a session:", (e as Error).name);
    return { error: STRIPE_FAILED };
  }
  redirect(url);
}
