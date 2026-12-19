import { getDb } from "@/db";
import { stripeWebhookConfig } from "@/lib/billing/config";
import { StripeCustomers } from "@/lib/billing/customers";
import { getStripe } from "@/lib/billing/stripe";
import { handleStripeEvent } from "@/lib/billing/webhook";

// Stripe signs the exact bytes it sends: read the raw body, per request, on Node.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const text = (body: string, status: number) => new Response(body, { status });

/**
 * Stripe webhook endpoint. Verifies the Stripe-Signature header against
 * STRIPE_WEBHOOK_SECRET with stripe.webhooks.constructEvent, then applies the
 * event (lib/billing/webhook.ts), which may cancel a deleted trader's
 * subscription through the Stripe API. 5xx answers make Stripe retry.
 */
export async function POST(req: Request) {
  const cfg = stripeWebhookConfig();
  if (!cfg) {
    console.warn("stripe webhook: billing is not configured");
    return text("Billing is not configured", 503);
  }
  const stripe = getStripe(cfg);
  const signature = req.headers.get("stripe-signature");
  const body = await req.text();
  let event;
  try {
    if (!signature) throw new Error("missing Stripe-Signature header");
    event = stripe.webhooks.constructEvent(body, signature, cfg.webhookSecret);
  } catch (e) {
    console.warn("stripe webhook: signature check failed:", (e as Error).name);
    return text("Invalid signature", 400);
  }
  try {
    const outcome = await handleStripeEvent(getDb(), event, new StripeCustomers(stripe), cfg.deploymentId);
    return Response.json({ received: true, outcome });
  } catch (e) {
    // Nothing was recorded (one transaction), so Stripe's retry applies it.
    console.error(`stripe webhook: ${event.type} ${event.id} failed:`, (e as Error).name);
    return text("Could not process the event", 500);
  }
}
