/**
 * The one list of every enum value in the database. schema.ts builds its
 * Postgres enums from these arrays and the app (forms, validation, labels)
 * imports them from here, so a value can't exist in one place and not the
 * other. Plain arrays with no Drizzle import, so client components can use them.
 *
 * The Python worker reads and writes these same words; docs/worker-contract.md
 * lists which ones it uses. Values match coach_engine's models (AccountInfo).
 */

export const TRADER_LEVELS = ["new", "experienced"] as const;
/** sim | prop evaluation | prop funded | live (spec §8.1). Same words as coach_engine AccountInfo.kind. */
export const ACCOUNT_KINDS = ["live", "eval", "funded", "sim"] as const;
/** coach_engine AccountInfo.drawdown_type. "static" is a fixed floor below the starting balance. */
export const DRAWDOWN_TYPES = ["eod", "intraday_trailing", "static"] as const;
export const REPORT_KINDS = ["initial", "cycle"] as const;
/** The trader's broker/platform (spec §8.1). Prefills uploads; parsers exist for some. */
export const PLATFORMS = ["tradovate", "ninjatrader", "rithmic", "other"] as const;

export const UPLOAD_STATUSES = ["pending", "parsed", "failed"] as const;
export const REPORT_STATUSES = ["pending", "ready", "held", "failed"] as const;
export const JOB_STATUSES = ["queued", "running", "done", "failed"] as const;
/**
 * traders.plan_status, set only by verified Stripe webhooks (lib/billing/webhook.ts).
 * free: never subscribed. active: Stripe subscription active or trialing.
 * past_due: payment needed (past_due, unpaid, paused). canceled: the subscription ended.
 */
export const PLAN_STATUSES = ["free", "active", "past_due", "canceled"] as const;

export type TraderLevel = (typeof TRADER_LEVELS)[number];
export type AccountKind = (typeof ACCOUNT_KINDS)[number];
export type DrawdownType = (typeof DRAWDOWN_TYPES)[number];
export type Platform = (typeof PLATFORMS)[number];
export type PlanStatus = (typeof PLAN_STATUSES)[number];
