/**
 * Applies verified Stripe webhook events to traders.plan_status. The route
 * (app/api/stripe/webhook) checks the signature first; this module trusts
 * only what Stripe signed, and links an event to a trader only through ids
 * this server set when it created the Checkout session (client_reference_id,
 * metadata.trader_id) or the Stripe customer id stored from such an event.
 *
 * Idempotent: each event id is recorded in stripe_events in the same
 * transaction that applies it, so a redelivery (or a concurrent duplicate,
 * which waits on the primary key) does nothing.
 *
 * Ordering: Stripe doesn't deliver in order, so an event created before the
 * one that last set the plan (traders.plan_updated_at) is ignored, and an
 * event about a subscription other than the trader's current one can only
 * replace it by activating.
 */
import { eq } from "drizzle-orm";
import type Stripe from "stripe";
import { z } from "zod";
import type { Db } from "@/db";
import type { PlanStatus } from "@/db/enums";
import { stripeEvents, traders, type Trader } from "@/db/schema";
import { planFromSubscription } from "./config";

export type WebhookOutcome = "processed" | "duplicate" | "ignored";
type Tx = Parameters<Parameters<Db["transaction"]>[0]>[0];

const idOf = (v: string | { id: string } | null | undefined): string | null =>
  typeof v === "string" ? v : (v?.id ?? null);
const traderIdFrom = (...vals: (string | null | undefined)[]): string | null =>
  vals.find((v) => v && z.uuid().safeParse(v).success) ?? null;

export async function handleStripeEvent(db: Db, event: Stripe.Event): Promise<WebhookOutcome> {
  return db.transaction(async (tx) => {
    const [fresh] = await tx
      .insert(stripeEvents)
      .values({ id: event.id, type: event.type })
      .onConflictDoNothing()
      .returning({ id: stripeEvents.id });
    if (!fresh) return "duplicate";
    const at = new Date(event.created * 1000);
    switch (event.type) {
      case "checkout.session.completed":
        return applyCheckout(tx, event.data.object, at);
      case "customer.subscription.created":
      case "customer.subscription.updated":
        return applySubscription(tx, event.data.object, at, false);
      case "customer.subscription.deleted":
        return applySubscription(tx, event.data.object, at, true);
      default:
        return "ignored";
    }
  });
}

async function traderById(tx: Tx, id: string | null): Promise<Trader | undefined> {
  if (!id) return undefined;
  // FOR UPDATE: two events for one trader apply one after the other.
  const [t] = await tx.select().from(traders).where(eq(traders.id, id)).for("update");
  return t;
}

async function traderByCustomer(tx: Tx, customerId: string | null): Promise<Trader | undefined> {
  if (!customerId) return undefined;
  const [t] = await tx.select().from(traders).where(eq(traders.stripeCustomerId, customerId)).for("update");
  return t;
}

async function setPlan(
  tx: Tx,
  trader: Trader,
  at: Date,
  plan: { status: PlanStatus; customerId: string; subscriptionId: string },
): Promise<WebhookOutcome> {
  if (trader.planUpdatedAt && at < trader.planUpdatedAt) return "ignored";
  if (trader.stripeSubscriptionId && trader.stripeSubscriptionId !== plan.subscriptionId && plan.status !== "active") {
    return "ignored";
  }
  await tx
    .update(traders)
    .set({
      planStatus: plan.status,
      stripeCustomerId: plan.customerId,
      stripeSubscriptionId: plan.subscriptionId,
      planUpdatedAt: at,
    })
    .where(eq(traders.id, trader.id));
  return "processed";
}

async function applyCheckout(tx: Tx, session: Stripe.Checkout.Session, at: Date): Promise<WebhookOutcome> {
  if (session.mode !== "subscription" || session.status !== "complete") return "ignored";
  if (session.payment_status !== "paid" && session.payment_status !== "no_payment_required") return "ignored";
  const customerId = idOf(session.customer);
  const subscriptionId = idOf(session.subscription);
  if (!customerId || !subscriptionId) return "ignored";
  const trader = await traderById(tx, traderIdFrom(session.client_reference_id, session.metadata?.trader_id));
  if (!trader) return "ignored";
  return setPlan(tx, trader, at, { status: "active", customerId, subscriptionId });
}

async function applySubscription(tx: Tx, sub: Stripe.Subscription, at: Date, deleted: boolean): Promise<WebhookOutcome> {
  const status = deleted ? "canceled" : planFromSubscription(sub.status);
  const customerId = idOf(sub.customer);
  if (!status || !customerId) return "ignored";
  const trader = (await traderByCustomer(tx, customerId)) ?? (await traderById(tx, traderIdFrom(sub.metadata?.trader_id)));
  if (!trader) return "ignored";
  return setPlan(tx, trader, at, { status, customerId, subscriptionId: sub.id });
}
