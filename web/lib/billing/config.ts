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

export const STRIPE_VARS = ["STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_PRICE_ID", "BILLING_DEPLOYMENT_ID"] as const;

/**
 * deploymentId (BILLING_DEPLOYMENT_ID) marks the Checkout sessions and
 * subscriptions this deployment creates, so a webhook only acts on its own
 * (one Stripe account may serve several deployments: staging, `stripe listen`).
 */
export type StripeConfig = { secretKey: string; webhookSecret: string; priceId: string; deploymentId: string };

export function missingStripeVars(env: Env = process.env): string[] {
  return STRIPE_VARS.filter((k) => !env[k]);
}

/**
 * What the webhook endpoint needs: the API key, the signing secret and the
 * deployment id (without it the endpoint can't tell its own events from
 * another deployment's). Not the price, so a deployment missing only
 * STRIPE_PRICE_ID still applies events.
 */
export function stripeWebhookConfig(
  env: Env = process.env,
): { secretKey: string; webhookSecret: string; deploymentId: string } | null {
  if (!env.STRIPE_SECRET_KEY || !env.STRIPE_WEBHOOK_SECRET || !env.BILLING_DEPLOYMENT_ID) return null;
  return { secretKey: env.STRIPE_SECRET_KEY, webhookSecret: env.STRIPE_WEBHOOK_SECRET, deploymentId: env.BILLING_DEPLOYMENT_ID };
}

/** Just the API key: enough to end a trader's billing (delete-all). */
export function stripeKeyConfig(env: Env = process.env): { secretKey: string } | null {
  return env.STRIPE_SECRET_KEY ? { secretKey: env.STRIPE_SECRET_KEY } : null;
}

/** The Stripe settings, or null unless all of them are set. */
export function stripeConfig(env: Env = process.env): StripeConfig | null {
  if (missingStripeVars(env).length) return null;
  return {
    secretKey: env.STRIPE_SECRET_KEY!,
    webhookSecret: env.STRIPE_WEBHOOK_SECRET!, priceId: env.STRIPE_PRICE_ID!,
    deploymentId: env.BILLING_DEPLOYMENT_ID!,
  };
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
 * card, counted from when the subscription first became past_due (traders.plan_past_due_at,
 * set only on that transition, so Stripe's retries don't extend it). 0 = blocked at once.
 * TODO(founder): pick a grace period (Stripe's retry schedule spans weeks).
 */
export const PAST_DUE_GRACE_MS = 0;

/** May this trader analyze an upload (store it and get a report)? Previewing is always free. */
export function canAnalyze(
  trader: { planStatus: PlanStatus; planPastDueAt?: Date | null },
  env: Env = process.env,
  now: Date = new Date(),
): boolean {
  if (!billingEnforced(env) || trader.planStatus === "active") return true;
  return (
    trader.planStatus === "past_due" &&
    PAST_DUE_GRACE_MS > 0 &&
    !!trader.planPastDueAt &&
    now.getTime() - trader.planPastDueAt.getTime() < PAST_DUE_GRACE_MS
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
