import { sql } from "drizzle-orm";
import {
  check,
  customType,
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

/** Raw bytes. Encrypted columns hold envelopes (docs/encryption-format.md). */
const bytea = customType<{ data: Buffer; driverData: Buffer }>({
  dataType: () => "bytea",
});

// Money and points are numeric (exact decimal), never float. Drizzle returns
// them as strings so no precision is lost on the way in or out.
const money = (name: string) => numeric(name, { precision: 12, scale: 2 });

export const traderLevel = pgEnum("trader_level", ["new", "experienced"]);
export const accountKind = pgEnum("account_kind", ["live", "eval", "sim"]);
export const drawdownType = pgEnum("drawdown_type", ["eod", "intraday_trailing"]);
export const reportKind = pgEnum("report_kind", ["initial", "cycle"]);

export const traders = pgTable("traders", {
  id: uuid("id").primaryKey().defaultRandom(),
  clerkUserId: text("clerk_user_id").notNull().unique(),
  tz: text("tz").notNull().default("America/New_York"),
  statedStopPts: numeric("stated_stop_pts", { precision: 10, scale: 2 }),
  level: traderLevel("level").notNull().default("new"),
});

export const accounts = pgTable(
  "accounts",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    externalName: text("external_name").notNull(),
    kind: accountKind("kind").notNull(),
    // Per contract, per side. Four decimals: some brokers charge e.g. $0.395.
    commissionPerSide: numeric("commission_per_side", { precision: 10, scale: 4 }).notNull(),
    drawdownLimit: money("drawdown_limit"),
    drawdownType: drawdownType("drawdown_type"),
  },
  (t) => [
    unique("accounts_trader_external_name_key").on(t.traderId, t.externalName),
    check("accounts_commission_nonnegative", sql`${t.commissionPerSide} >= 0`),
    check("accounts_drawdown_limit_positive", sql`${t.drawdownLimit} IS NULL OR ${t.drawdownLimit} > 0`),
    check("accounts_drawdown_pair", sql`(${t.drawdownLimit} IS NULL) = (${t.drawdownType} IS NULL)`),
  ],
);

export const uploads = pgTable("uploads", {
  id: uuid("id").primaryKey().defaultRandom(),
  traderId: uuid("trader_id")
    .notNull()
    .references(() => traders.id, { onDelete: "cascade" }),
  platform: text("platform").notNull(),
  sourceTz: text("source_tz").notNull(),
  status: text("status").notNull(),
  warnings: jsonb("warnings").notNull().default([]),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const fills = pgTable(
  "fills",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    uploadId: uuid("upload_id")
      .notNull()
      .references(() => uploads.id, { onDelete: "cascade" }),
    accountId: uuid("account_id")
      .notNull()
      .references(() => accounts.id, { onDelete: "cascade" }),
    payloadEnc: bytea("payload_enc").notNull(),
    fingerprint: text("fingerprint").notNull(),
    fillId: text("fill_id"),
  },
  // Not unique: genuinely repeated identical fills are legal (engine ingest.dedupe).
  (t) => [index("fills_account_fingerprint_idx").on(t.accountId, t.fingerprint)],
);

export const reports = pgTable("reports", {
  id: uuid("id").primaryKey().defaultRandom(),
  traderId: uuid("trader_id")
    .notNull()
    .references(() => traders.id, { onDelete: "cascade" }),
  kind: reportKind("kind").notNull(),
  engineResultEnc: bytea("engine_result_enc"),
  reportJson: jsonb("report_json"),
  status: text("status").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true }).notNull().defaultNow(),
});

export const plans = pgTable(
  "plans",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    traderId: uuid("trader_id")
      .notNull()
      .references(() => traders.id, { onDelete: "cascade" }),
    cycleNo: integer("cycle_no").notNull(),
    rules: jsonb("rules").notNull(),
    targets: jsonb("targets").notNull(),
    adoptedAt: timestamp("adopted_at", { withTimezone: true }),
  },
  (t) => [unique("plans_trader_cycle_key").on(t.traderId, t.cycleNo)],
);

export const jobs = pgTable("jobs", {
  id: uuid("id").primaryKey().defaultRandom(),
  kind: text("kind").notNull(),
  payload: jsonb("payload").notNull(),
  status: text("status").notNull().default("queued"),
  attempts: integer("attempts").notNull().default(0),
  error: text("error"),
});

export const shareLinks = pgTable("share_links", {
  id: uuid("id").primaryKey().defaultRandom(),
  reportId: uuid("report_id")
    .notNull()
    .references(() => reports.id, { onDelete: "cascade" }),
  token: text("token").notNull().unique(),
  revokedAt: timestamp("revoked_at", { withTimezone: true }),
});

export type Trader = typeof traders.$inferSelect;
export type Account = typeof accounts.$inferSelect;
export type NewAccount = typeof accounts.$inferInsert;
export type Fill = typeof fills.$inferSelect;
