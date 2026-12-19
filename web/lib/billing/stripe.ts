/**
 * The Stripe client, made lazily from env (lib/billing/config.ts), so builds
 * and keyless dev runs never construct one.
 */
import "server-only";
import Stripe from "stripe";
import type { StripeConfig } from "./config";

let client: { key: string; stripe: Stripe } | null = null;

export function getStripe(cfg: Pick<StripeConfig, "secretKey">): Stripe {
  if (client?.key !== cfg.secretKey) {
    client = { key: cfg.secretKey, stripe: new Stripe(cfg.secretKey, { maxNetworkRetries: 2, appInfo: { name: "trading-coach" } }) };
  }
  return client.stripe;
}
