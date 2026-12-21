/**
 * The database schema: the single source of truth for the web app AND the
 * Python worker (progress.md "Ruling (integration)"). The worker builds its
 * test database from the migrations generated from this file; what it reads
 * and writes is listed in docs/worker-contract.md. Enum values live in
 * ./enums.ts.
 */
import { sql } from "drizzle-orm";
import {
  bigint,
  check,
  customType,
  foreignKey,
  index,
  integer,
  jsonb,
  numeric,
  pgEnum,
  pgTable,
  text,
  timestamp,
  unique,
  uuid,
} from "drizzle-orm/pg-core";
import {
  ACCOUNT_KINDS,
  DRAWDOWN_TYPES,
  JOB_STATUSES,
  PLAN_STATUSES,
  PLATFORMS,
  REPORT_KINDS,
  REPORT_STATUSES,
  TRADER_LEVELS,
  UPLOAD_STATUSES,
} from "./enums";

/**
 * Raw bytes. Encrypted columns hold envelopes (docs/encryption-format.md),
 * sealed with the context "<table>:<trader_id>".
 */
const bytea = customType<{ data: Buffer; driverData: Buffer }>({
  dataType: () => "bytea",
});

// Money and points are numeric (exact decimal), never float. Drizzle returns
// them as strings so no precision is lost on the way in or out.
const money = (name: string) => numeric(name, { precision: 12, scale: 2 });
// Per contract, per side. Four decimals: some brokers charge e.g. $0.395.
const commission = (name: string) => numeric(name, { precision: 10, scale: 4 });

export const traderLevel = pgEnum("trader_level", TRADER_LEVELS);
export const accountKind = pgEnum("account_kind", ACCOUNT_KINDS);
export const drawdownType = pgEnum("drawdown_type", DRAWDOWN_TYPES);
export const reportKind = pgEnum("report_kind", REPORT_KINDS);
export const platform = pgEnum("platform", PLATFORMS);
export const uploadStatus = pgEnum("upload_status", UPLOAD_STATUSES);
export const reportStatus = pgEnum("report_status", REPORT_STATUSES);
export const jobStatus = pgEnum("job_status", JOB_STATUSES);
export const planStatus = pgEnum("plan_status", PLAN_STATUSES);

export const traders = pgTable(
  "traders",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    clerkUserId: text("clerk_user_id").notNull().unique(),
    /** IANA time zone the trader lives in (spec §8.1, default US Eastern). */
    tz: text("tz").notNull().default("America/New_York"),
    /** Broker/platform; prefills the upload's platform. Null = not said. */
    platform: platform("platform"),
    /** Prefills new accounts' commission per side. Null = no default given. */
    defaultCommissionPerSide: commission("default_commission_per_side"),
    /**
     * The trader's risk plan (lib/risk.ts, coach_engine.risk). 1R is either the dollars
     * a whole position risks or a stop in points: the form stores one and clears the
     * other; the engine lets dollars win. rewardR is their target in R.
     */
    riskPerTradeUsd: numeric("risk_per_trade_usd", { precision: 10, scale: 2 }),
    statedStopPts: numeric("stated_stop_pts", { precision: 10, scale: 2 }),
    rewardR: numeric("reward_r", { precision: 5, scale: 2 }),
    /** Null = let the engine decide from the record size; "new" is sticky in the engine. */
    level: traderLevel("level"),
    /**
     * Billing (lib/billing). Written only from signature-verified Stripe
     * webhooks, never from anything a client sends.
     */
    planStatus: planStatus("plan_status").notNull().default("free"),
    stripeCustomerId: text("stripe_customer_id").unique(),
    /** The subscription plan_status follows; events about other subscriptions can only replace it by activating. */
    stripeSubscriptionId: text("stripe_subscription_id"),
    /** `created` of the Stripe event that last set the plan; older events are ignored (Stripe doesn't order deliveries). */
    planUpdatedAt: timestamp("plan_updated_at", { withTimezone: true }),
    /**
     * `created` of the event that moved the plan into past_due; set only on that
     * transition (not by later past_due events), null otherwise. The past_due
     * grace period is counted from here.
     */
    planPastDueAt: timestamp("plan_past_due_at", { withTimezone: true }),
    /**
     * The trader's latest Checkout session: reused while it is open (no second
     * subscription from a second tab), and closed by delete-all so it can't be
     * completed after the account is gone.
     */
    stripeCheckoutSessionId: text("stripe_checkout_session_id"),
  },
  (t) => [
    check(
      "traders_default_commission_nonnegative",
      sql`${t.defaultCommissionPerSide} IS NULL OR ${t.defaultCommissionPerSide} >= 0`,
    ),
    check("traders_stated_stop_positive", sql`${t.statedStopPts} IS NULL OR ${t.statedStopPts} > 0`),
    check("traders_risk_per_trade_positive", sql`${t.riskPerTradeUsd} IS NULL OR ${t.riskPerTradeUsd} > 0`),
    check("traders_reward_r_positive", sql`${t.rewardR} IS NULL OR ${t.rewardR} > 0`),
  ],
);

export const accounts = pgTable(
  "accounts",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    externalName: text("external_name").notNull(),
    kind: accountKind("kind").notNull(),
    /** Used only for fills whose export carries no commission. */
    commissionPerSide: commission("commission_per_side").notNull(),
    drawdownLimit: money("drawdown_limit"),
    drawdownType: drawdownType("drawdown_type"),
  },
  (t) => [
    unique("accounts_trader_external_name_key").on(t.traderId, t.externalName),
    // Target of fills' composite foreign key: a fill's account belongs to the fill's trader.
    unique("accounts_id_trader_key").on(t.id, t.traderId),
    check("accounts_commission_nonnegative", sql`${t.commissionPerSide} >= 0`),
    check("accounts_drawdown_limit_positive", sql`${t.drawdownLimit} IS NULL OR ${t.drawdownLimit} > 0`),
    check("accounts_drawdown_pair", sql`(${t.drawdownLimit} IS NULL) = (${t.drawdownType} IS NULL)`),
  ],
);

export const uploads = pgTable(
  "uploads",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    /** "auto", "mapped" or a parser name (the worker's /analyze platform). */
    platform: text("platform").notNull(),
    sourceTz: text("source_tz").notNull(),
    status: uploadStatus("status").notNull().default("pending"),
    warnings: jsonb("warnings").notNull().default([]),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [
    // Target of fills' composite foreign key: a fill's upload belongs to the fill's trader.
    unique("uploads_id_trader_key").on(t.id, t.traderId),
    index("uploads_trader_idx").on(t.traderId),
  ],
);

export const fills = pgTable(
  "fills",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    uploadId: uuid("upload_id").notNull(),
    accountId: uuid("account_id").notNull(),
    /** Envelope of the engine's Fill JSON, context "fills:<trader_id>". */
    payloadEnc: bytea("payload_enc").notNull(),
    /**
     * Lowercase hex HMAC-SHA256, key = FINGERPRINT_KEY (base64, 32 bytes),
     * message = UTF-8 of coach_engine.ingest.fill_fingerprint(fill). Keyed so
     * the low-entropy fill fields can't be brute-forced from the database.
     */
    fingerprint: text("fingerprint").notNull(),
    fillId: text("fill_id"),
  },
  (t) => [
    foreignKey({
      name: "fills_upload_trader_fk",
      columns: [t.uploadId, t.traderId],
      foreignColumns: [uploads.id, uploads.traderId],
    }).onDelete("cascade"),
    foreignKey({
      name: "fills_account_trader_fk",
      columns: [t.accountId, t.traderId],
      foreignColumns: [accounts.id, accounts.traderId],
    }).onDelete("cascade"),
    check("fills_fingerprint_hmac_hex", sql`${t.fingerprint} ~ '^[0-9a-f]{64}$'`),
    // Not unique: genuinely repeated identical fills are legal (engine ingest.dedupe).
    index("fills_account_fingerprint_idx").on(t.accountId, t.fingerprint),
    index("fills_upload_idx").on(t.uploadId),
    index("fills_trader_idx").on(t.traderId),
  ],
);

/**
 * Rows of an uploaded order-history export (optional, beside the fills): the
 * engine's Order JSON (coach_engine.models.Order), one envelope per row, context
 * "orders:<trader_id>". They give true 1R (the trader's real stop) and stop /
 * target / manual exit classification. Only orders on the trader's known
 * accounts are stored. Deduped across uploads by the worker, like fills.
 */
export const orders = pgTable(
  "orders",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    uploadId: uuid("upload_id").notNull(),
    accountId: uuid("account_id").notNull(),
    /** Envelope of the engine's Order JSON, context "orders:<trader_id>". */
    payloadEnc: bytea("payload_enc").notNull(),
  },
  (t) => [
    foreignKey({
      name: "orders_upload_trader_fk",
      columns: [t.uploadId, t.traderId],
      foreignColumns: [uploads.id, uploads.traderId],
    }).onDelete("cascade"),
    foreignKey({
      name: "orders_account_trader_fk",
      columns: [t.accountId, t.traderId],
      foreignColumns: [accounts.id, accounts.traderId],
    }).onDelete("cascade"),
    index("orders_upload_idx").on(t.uploadId),
    index("orders_trader_idx").on(t.traderId),
  ],
);

export const reports = pgTable(
  "reports",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    kind: reportKind("kind").notNull(),
    /** Envelope of the EngineResult JSON, context "reports:<trader_id>". */
    engineResultEnc: bytea("engine_result_enc"),
    /** Envelope of the ResolvedReport JSON (held: outcome codes only), context "reports:<trader_id>". */
    reportEnc: bytea("report_enc"),
    status: reportStatus("status").notNull().default("pending"),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [index("reports_trader_idx").on(t.traderId)],
);

/**
 * A trader's adopted plans, one row per cycle (spec §9.5). The current plan is
 * the highest cycle_no. Adopting again inserts the next cycle_no, and only once
 * the trader confirms (lib/plans.ts). Earlier rows are kept as history.
 */
export const plans = pgTable(
  "plans",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    cycleNo: integer("cycle_no").notNull(),
    /**
     * Envelope of {"rules": RuleSpec[], "targets": [{"metric_id", "target"}]},
     * context "plans:<trader_id>". The rules are engine RuleSpecs exactly as the
     * report wrote them; each target is a decimal string. Trader-derived, so
     * never stored in plaintext.
     */
    planEnc: bytea("plan_enc").notNull(),
    /** The report the rules were adopted from; NULL once that report is deleted. */
    sourceReportId: uuid("source_report_id").references(() => reports.id, { onDelete: "set null" }),
    /** The cycle starts at the trader's first decision entered at or after this time. */
    adoptedAt: timestamp("adopted_at", { withTimezone: true }).notNull().defaultNow(),
    /**
     * Envelope of the cycle's progress (coach_engine.cycle.ProgressView JSON: display
     * strings only), context "plans:<trader_id>". The worker rewrites it after each
     * upload's report job; NULL until the first one after adoption.
     */
    progressEnc: bytea("progress_enc"),
    progressAt: timestamp("progress_at", { withTimezone: true }),
    /** The cycle review report, set once when the cycle reaches 100 decisions (so it runs once). */
    cycleReportId: uuid("cycle_report_id")
      .unique("plans_cycle_report_key")
      .references(() => reports.id, { onDelete: "set null" }),
  },
  (t) => [
    unique("plans_trader_cycle_key").on(t.traderId, t.cycleNo),
    check("plans_cycle_no_positive", sql`${t.cycleNo} >= 1`),
  ],
);

export const jobs = pgTable(
  "jobs",
  {
    // Increases with insertion, so the worker takes queued jobs FIFO by id.
    id: bigint("id", { mode: "number" }).primaryKey().generatedAlwaysAsIdentity(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    kind: text("kind").notNull(),
    /** Ids and the report kind only; never trader data. */
    payload: jsonb("payload").notNull().default({}),
    status: jobStatus("status").notNull().default("queued"),
    attempts: integer("attempts").notNull().default(0),
    /** When the running worker claimed (or last refreshed) it; the lease. Null unless running. */
    lockedAt: timestamp("locked_at", { withTimezone: true }),
    /** An error code and exception type; never a message that can name accounts. */
    error: text("error"),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [
    // The lease is set exactly while a worker holds the job.
    check("jobs_locked_iff_running", sql`(${t.status} = 'running') = (${t.lockedAt} IS NOT NULL)`),
    index("jobs_queued_idx").on(t.id).where(sql`${t.status} = 'queued'`),
    index("jobs_running_locked_idx").on(t.lockedAt).where(sql`${t.status} = 'running'`),
    index("jobs_trader_idx").on(t.traderId),
  ],
);

export const shareLinks = pgTable(
  "share_links",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    reportId: uuid("report_id")
      .notNull()
      .references(() => reports.id, { onDelete: "cascade" }),
    /** SHA-256 of the token. The token itself is shown once and never stored. */
    tokenHash: bytea("token_hash").notNull().unique(),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
    revokedAt: timestamp("revoked_at", { withTimezone: true }),
  },
  (t) => [
    check("share_links_token_hash_sha256", sql`octet_length(${t.tokenHash}) = 32`),
    index("share_links_report_idx").on(t.reportId),
  ],
);

/**
 * A trader's saved column mappings for exports no parser recognises. `map` is
 * the engine's ColumnMap JSON (coach_engine.parsers.base.ColumnMap, snake_case
 * keys), sent to the worker as-is. Header names only: never row data.
 */
export const columnMaps = pgTable(
  "column_maps",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    name: text("name").notNull(),
    map: jsonb("map").notNull(),
    createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
  },
  (t) => [unique("column_maps_trader_name_key").on(t.traderId, t.name)],
);

/**
 * Stripe webhook event ids already processed, so a redelivery is applied once.
 * Event id and type only: nothing that names a trader.
 */
export const stripeEvents = pgTable("stripe_events", {
  id: text("id").primaryKey(),
  type: text("type").notNull(),
  processedAt: timestamp("processed_at", { withTimezone: true }).notNull().defaultNow(),
});

export type Trader = typeof traders.$inferSelect;
export type Account = typeof accounts.$inferSelect;
export type NewAccount = typeof accounts.$inferInsert;
export type Fill = typeof fills.$inferSelect;
export type OrderRow = typeof orders.$inferSelect;
export type Report = typeof reports.$inferSelect;
export type Job = typeof jobs.$inferSelect;
export type PlanRow = typeof plans.$inferSelect;
export type ColumnMapRow = typeof columnMaps.$inferSelect;
