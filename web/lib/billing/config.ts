/**
 * Billing configuration and the subscription gate. Pure: reads only the env
 * passed in (process.env by default), so it is easy to test.
 *
 * Stripe is configured only from env vars (see .env.example); there are no
 * keys in the code. Pricing is undecided, so the price is a config value too
 * (STRIPE_PRICE_ID, a recurring Price made in the Stripe dashboard).
 */
import type { PlanStatus } from "@/db/enums";

type Env = Record<string, string | undefined>;

export const STRIPE_VARS = ["STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_PRICE_ID"] as const;

export type StripeConfig = { secretKey: string; webhookSecret: string; priceId: string };

export function missingStripeVars(env: Env = process.env): string[] {
  return STRIPE_VARS.filter((k) => !env[k]);
}

/**
 * What the webhook endpoint needs: the API key and the signing secret. Not the
 * price, so a deployment missing only STRIPE_PRICE_ID still applies events.
 */
export function stripeWebhookConfig(env: Env = process.env): { secretKey: string; webhookSecret: string } | null {
  if (!env.STRIPE_SECRET_KEY || !env.STRIPE_WEBHOOK_SECRET) return null;
  return { secretKey: env.STRIPE_SECRET_KEY, webhookSecret: env.STRIPE_WEBHOOK_SECRET };
}

/** The Stripe settings, or null unless all of them are set. */
export function stripeConfig(env: Env = process.env): StripeConfig | null {
  if (missingStripeVars(env).length) return null;
  return { secretKey: env.STRIPE_SECRET_KEY!, webhookSecret: env.STRIPE_WEBHOOK_SECRET!, priceId: env.STRIPE_PRICE_ID! };
}

/**
 * Whether uploads beyond the free preview need an active subscription. Yes
 * whenever Stripe is configured, and always in production even without it
 * (fail closed: a deployment missing its Stripe settings gives nothing away).
 * Development and tests without Stripe run ungated.
 */
export function billingEnforced(env: Env = process.env): boolean {
  return stripeConfig(env) !== null || env.NODE_ENV === "production" || env.VERCEL_ENV === "production";
}

/**
 * How long a past_due trader keeps getting reports while Stripe retries the
 * card, counted from the event that made them past_due. 0 = blocked at once.
 * TODO(founder): pick a grace period (Stripe's retry schedule spans weeks).
 */
export const PAST_DUE_GRACE_MS = 0;

/** May this trader analyze an upload (store it and get a report)? Previewing is always free. */
export function canAnalyze(
  trader: { planStatus: PlanStatus; planUpdatedAt?: Date | null },
  env: Env = process.env,
  now: Date = new Date(),
): boolean {
  if (!billingEnforced(env) || trader.planStatus === "active") return true;
  return (
    trader.planStatus === "past_due" &&
    PAST_DUE_GRACE_MS > 0 &&
    !!trader.planUpdatedAt &&
    now.getTime() - trader.planUpdatedAt.getTime() < PAST_DUE_GRACE_MS
  );
}

/** A Stripe subscription status as a plan status; null = no change (first payment still in progress). */
export function planFromSubscription(status: string): PlanStatus | null {
  switch (status) {
    case "active":
    case "trialing":
      return "active";
    case "past_due":
    case "unpaid":
    case "paused": // not paying, not canceled; the billing page words past_due to cover both
      return "past_due";
    case "canceled":
    case "incomplete_expired":
      return "canceled";
    default:
      return null;
  }
}
