"use server";

import { redirect } from "next/navigation";
import { requireTrader } from "@/lib/auth";
import { stripeConfig } from "@/lib/billing/config";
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
 */
export async function startCheckout(): Promise<BillingState> {
  const trader = await requireTrader();
  const cfg = stripeConfig();
  if (!cfg) return { error: NOT_CONFIGURED };
  if (trader.planStatus === "active") redirect("/settings/billing");
  let url: string | null;
  try {
    const session = await getStripe(cfg).checkout.sessions.create({
      mode: "subscription",
      line_items: [{ price: cfg.priceId, quantity: 1 }],
      client_reference_id: trader.id,
      metadata: { trader_id: trader.id },
      subscription_data: { metadata: { trader_id: trader.id } },
      ...(trader.stripeCustomerId ? { customer: trader.stripeCustomerId } : {}),
      success_url: billingUrl("?checkout=success"),
      cancel_url: billingUrl("?checkout=canceled"),
    });
    url = session.url;
  } catch (e) {
    console.error("checkout: could not create a session:", (e as Error).name);
    return { error: STRIPE_FAILED };
  }
  if (!url) return { error: STRIPE_FAILED };
  redirect(url);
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
