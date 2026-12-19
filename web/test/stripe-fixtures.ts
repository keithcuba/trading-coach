/**
 * Stripe CLI-shaped webhook events (test/fixtures/stripe) for a test trader,
 * and signing them the way Stripe does. Test-only secrets.
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import Stripe from "stripe";

export const TEST_WEBHOOK_SECRET = "whsec_test_not_a_real_secret";
export const TEST_DEPLOYMENT_ID = "test-deployment";
export const TEST_STRIPE_ENV = {
  STRIPE_SECRET_KEY: "sk_test_not_a_real_key",
  STRIPE_WEBHOOK_SECRET: TEST_WEBHOOK_SECRET,
  STRIPE_PRICE_ID: "price_test_fixture",
  BILLING_DEPLOYMENT_ID: TEST_DEPLOYMENT_ID,
};

export type FixtureName = "checkout.session.completed" | "customer.subscription.updated" | "customer.subscription.deleted";

type Json = Record<string, unknown>;

/** The fixture event for `traderId`, with `id`/`created` and data.object fields overridden. */
export function stripeEvent(
  name: FixtureName,
  traderId: string,
  over: { id?: string; created?: number; object?: Json } = {},
): Stripe.Event {
  const raw = readFileSync(path.join(import.meta.dirname, "fixtures", "stripe", `${name}.json`), "utf8");
  const event = JSON.parse(raw.replaceAll("__TRADER_ID__", traderId).replaceAll("__DEPLOYMENT_ID__", TEST_DEPLOYMENT_ID)) as Json & { data: { object: Json } };
  if (over.id) event.id = over.id;
  if (over.created) event.created = over.created;
  if (over.object) event.data.object = { ...event.data.object, ...over.object };
  return event as unknown as Stripe.Event;
}

/** The raw body and Stripe-Signature header for an event, as Stripe would send it. */
export function signed(event: unknown, secret = TEST_WEBHOOK_SECRET): { body: string; signature: string } {
  const body = JSON.stringify(event, null, 2);
  const signature = Stripe.webhooks.generateTestHeaderString({ payload: body, secret });
  return { body, signature };
}
