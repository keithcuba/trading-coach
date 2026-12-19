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
 * replace it by activating. At the same `created` second (Stripe often stamps
 * related events alike), a cancellation of the current subscription wins.
 *
 * Deployments: the Stripe account may serve several deployments; an event
 * whose session/subscription metadata lacks this deployment's id is
 * acknowledged and left alone (other_deployment), so a deployment never
 * cancels another's subscriptions as "orphans".
 *
 * Orphans: an activating event naming one of our trader ids (server-set
 * metadata) for which no trader row exists means the trader deleted their
 * account before the webhook arrived (or completed an open Checkout after).
 * The subscription is canceled in Stripe at once, and the customer deleted if
 * Checkout made it for that session, inside the transaction: if Stripe fails,
 * nothing is recorded and Stripe's retry tries again. (Not moved after the
 * commit: the event id would then be recorded before the cancel succeeded, so
 * a failed cancel could never be retried, and undoing the record afterwards
 * isn't atomic. The cost is a connection held for Stripe's retries, at most
 * a few seconds, on a rare path.)
 */
import { eq } from "drizzle-orm";
import type Stripe from "stripe";
import { z } from "zod";
import type { Db } from "@/db";
import type { PlanStatus } from "@/db/enums";
import { stripeEvents, traders, type Trader } from "@/db/schema";
import { planFromSubscription } from "./config";
import { DEPLOYMENT_KEY, NEW_CUSTOMER_KEY, type BillingCustomers } from "./customers";

/** other_deployment: made by another deployment on this Stripe account; nothing done, not recorded. orphan_canceled: billing ended for a deleted trader. conflict: customer already on another trader (logged). */
export type WebhookOutcome = "processed" | "duplicate" | "ignored" | "orphan_canceled" | "conflict" | "other_deployment";
type Tx = Parameters<Parameters<Db["transaction"]>[0]>[0];

const HANDLED = new Set<string>([
  "checkout.session.completed",
  "customer.subscription.created",
  "customer.subscription.updated",
  "customer.subscription.deleted",
]);

const idOf = (v: string | { id: string } | null | undefined): string | null =>
  typeof v === "string" ? v : (v?.id ?? null);
const traderIdFrom = (...vals: (string | null | undefined)[]): string | null =>
  vals.find((v) => v && z.uuid().safeParse(v).success) ?? null;

export async function handleStripeEvent(
  db: Db,
  event: Stripe.Event,
  billing: BillingCustomers,
  deploymentId: string,
): Promise<WebhookOutcome> {
  // Only events about this deployment's own sessions and subscriptions are acted on, orphans
  // included. Checked first, and not recorded: the event is not this database's business.
  if (HANDLED.has(event.type) && (event.data.object as { metadata?: Stripe.Metadata | null }).metadata?.[DEPLOYMENT_KEY] !== deploymentId) {
    return "other_deployment";
  }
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
        return applyCheckout(tx, billing, event.data.object, at);
      case "customer.subscription.created":
      case "customer.subscription.updated":
        return applySubscription(tx, billing, event.data.object, at, false);
      case "customer.subscription.deleted":
        return applySubscription(tx, billing, event.data.object, at, true);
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

const isUniqueViolation = (e: unknown): boolean => {
  const err = e as { code?: string; cause?: { code?: string } };
  return err?.code === "23505" || err?.cause?.code === "23505";
};

async function setPlan(
  tx: Tx,
  trader: Trader,
  at: Date,
  plan: { status: PlanStatus; customerId: string; subscriptionId: string },
): Promise<WebhookOutcome> {
  const last = trader.planUpdatedAt;
  if (last && at < last) return "ignored";
  const sameSubscription = trader.stripeSubscriptionId === plan.subscriptionId;
  if (trader.stripeSubscriptionId && !sameSubscription && plan.status !== "active") return "ignored";
  // Same second as the last applied event: an end of the current subscription stands.
  if (last && at.getTime() === last.getTime() && sameSubscription && trader.planStatus === "canceled" && plan.status !== "canceled") {
    return "ignored";
  }
  try {
    // A savepoint, so a unique conflict doesn't abort the event's transaction.
    await tx.transaction((sp) =>
      sp
        .update(traders)
        .set({
          planStatus: plan.status,
          stripeCustomerId: plan.customerId,
          stripeSubscriptionId: plan.subscriptionId,
          planUpdatedAt: at,
          // Grace is counted from the transition into past_due, not from later past_due events.
          planPastDueAt: plan.status === "past_due" ? (trader.planStatus === "past_due" ? (trader.planPastDueAt ?? at) : at) : null,
        })
        .where(eq(traders.id, trader.id)),
    );
  } catch (e) {
    if (!isUniqueViolation(e)) throw e;
    // The customer is stored on another trader. Can't happen with ids we set;
    // retrying won't change it, so answer handled and leave it to an operator.
    console.error(`stripe webhook: customer ${plan.customerId} already belongs to another trader; not applied to ${trader.id}`);
    return "conflict";
  }
  return "processed";
}

/** End billing for a trader id that no longer has a row (see the header). */
async function endOrphan(
  billing: BillingCustomers,
  traderId: string,
  ids: { customerId: string; subscriptionId: string; newCustomer: boolean },
): Promise<WebhookOutcome> {
  console.warn(`stripe webhook: trader ${traderId} no longer exists; canceling subscription ${ids.subscriptionId}`);
  await billing.cancelSubscription(ids.subscriptionId);
  if (ids.newCustomer) await billing.deleteCustomer(ids.customerId);
  return "orphan_canceled";
}

async function applyCheckout(
  tx: Tx,
  billing: BillingCustomers,
  session: Stripe.Checkout.Session,
  at: Date,
): Promise<WebhookOutcome> {
  if (session.mode !== "subscription" || session.status !== "complete") return "ignored";
  if (session.payment_status !== "paid" && session.payment_status !== "no_payment_required") return "ignored";
  const customerId = idOf(session.customer);
  const subscriptionId = idOf(session.subscription);
  if (!customerId || !subscriptionId) return "ignored";
  const traderId = traderIdFrom(session.client_reference_id, session.metadata?.trader_id);
  const trader = await traderById(tx, traderId);
  if (!trader) {
    if (!traderId) return "ignored";
    return endOrphan(billing, traderId, {
      customerId,
      subscriptionId,
      newCustomer: session.metadata?.[NEW_CUSTOMER_KEY] === "true",
    });
  }
  return setPlan(tx, trader, at, { status: "active", customerId, subscriptionId });
}

async function applySubscription(
  tx: Tx,
  billing: BillingCustomers,
  sub: Stripe.Subscription,
  at: Date,
  deleted: boolean,
): Promise<WebhookOutcome> {
  const status = deleted ? "canceled" : planFromSubscription(sub.status);
  const customerId = idOf(sub.customer);
  if (!status || !customerId) return "ignored";
  const traderId = traderIdFrom(sub.metadata?.trader_id);
  const trader = (await traderByCustomer(tx, customerId)) ?? (await traderById(tx, traderId));
  if (!trader) {
    // Still billing (active, or past_due and being retried) with no trader to bill.
    if (!traderId || status === "canceled") return "ignored";
    return endOrphan(billing, traderId, {
      customerId,
      subscriptionId: sub.id,
      newCustomer: sub.metadata?.[NEW_CUSTOMER_KEY] === "true",
    });
  }
  return setPlan(tx, trader, at, { status, customerId, subscriptionId: sub.id });
}
