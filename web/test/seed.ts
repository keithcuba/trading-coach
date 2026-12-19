/**
 * Seeds a trader with a row in every table, for report, share and delete-all
 * tests (vitest and Playwright). Synthetic data only. Relative imports so
 * Playwright can load it too.
 */
import { createHash, randomUUID } from "node:crypto";
import type { Db } from "../db";
import * as s from "../db/schema";
import { encryptJson, type KeyWrapper } from "../lib/crypto";
import { insertFill } from "../lib/fills";
import { hashShareToken, newShareToken } from "../lib/share";
import { ENGINE_RESULT, HELD_REPORT, READY_REPORT } from "./fixtures/report";

export async function seedReport(
  db: Db,
  wrapper: KeyWrapper,
  traderId: string,
  status: "ready" | "held" | "pending" | "failed",
): Promise<s.Report> {
  const ctx = { table: "reports", traderId };
  const reportEnc =
    status === "ready"
      ? await encryptJson(READY_REPORT, wrapper, ctx)
      : status === "held"
        ? await encryptJson(HELD_REPORT, wrapper, ctx)
        : null;
  const engineResultEnc = status === "ready" || status === "held" ? await encryptJson(ENGINE_RESULT, wrapper, ctx) : null;
  const [row] = await db.insert(s.reports).values({ traderId, kind: "initial", status, reportEnc, engineResultEnc }).returning();
  return row;
}

/** A valid engine Order (coach_engine.models.Order JSON, as the worker stores it) on SIM-ACCT-1. */
export const SEED_ORDER = {
  account: "SIM-ACCT-1",
  symbol: "MESH6",
  root: "MES",
  expiry: "2026-03",
  side: "S",
  type: "stop",
  stop_price: "4990.00",
  status: "working",
  placed_ts: "2026-03-02T09:35:00-05:00",
  cancelled_ts: null,
  filled_ts: null,
  order_id: "SEED-1",
};

export async function seedTraderEverywhere(db: Db, wrapper: KeyWrapper, clerkUserId = `user_seed_${randomUUID()}`) {
  const [trader] = await db.insert(s.traders).values({ clerkUserId }).returning();
  const [account] = await db
    .insert(s.accounts)
    .values({ traderId: trader.id, externalName: "SIM-ACCT-1", kind: "sim", commissionPerSide: "0.35" })
    .returning();
  const [upload] = await db
    .insert(s.uploads)
    .values({ traderId: trader.id, platform: "tradovate", sourceTz: "America/New_York", status: "parsed" })
    .returning();
  await insertFill(db, wrapper, {
    traderId: trader.id,
    uploadId: upload.id,
    accountId: account.id,
    payload: { symbol: "MESH6", side: "Buy", qty: 1, price: "5000.25" },
    fingerprint: createHash("sha256").update(randomUUID()).digest("hex"),
  });
  await db.insert(s.orders).values({
    traderId: trader.id,
    uploadId: upload.id,
    accountId: account.id,
    payloadEnc: await encryptJson(SEED_ORDER, wrapper, { table: "orders", traderId: trader.id }),
  });
  const ready = await seedReport(db, wrapper, trader.id, "ready");
  const held = await seedReport(db, wrapper, trader.id, "held");
  await db.insert(s.plans).values({
    traderId: trader.id,
    cycleNo: 1,
    planEnc: await encryptJson({ rules: [], targets: [] }, wrapper, { table: "plans", traderId: trader.id }),
    sourceReportId: ready.id,
  });
  await db.insert(s.jobs).values({
    traderId: trader.id,
    kind: "report",
    payload: { upload_id: upload.id, report_id: ready.id, report_kind: "initial" },
    status: "done",
  });
  await db.insert(s.columnMaps).values({
    traderId: trader.id,
    name: "Synthetic broker",
    map: {
      account: "Acct",
      symbol: "Sym",
      side: "Side",
      qty: "Qty",
      price: "Px",
      timestamp: "Time",
      timestamp_format: "%Y-%m-%dT%H:%M:%S",
      side_values: { BUY: "B", SELL: "S" },
    },
  });
  const token = newShareToken();
  await db.insert(s.shareLinks).values({ reportId: ready.id, tokenHash: hashShareToken(token) });
  return { trader, account, upload, ready, held, token };
}

/**
 * Rows belonging to the trader in every public table (except Drizzle's own).
 * Tables with a trader_id column are counted by it; share_links through the
 * given report ids. A table with neither fails loudly, so a new table can't
 * slip past the delete-all check unnoticed. stripe_events is skipped: it holds
 * no trader data.
 */
export async function countTraderRows(db: Db, traderId: string, reportIds: string[]): Promise<Record<string, number>> {
  const { rows: tables } = await db.$client.query<{ table_name: string; has_trader: boolean }>(
    `SELECT t.table_name,
            EXISTS (SELECT 1 FROM information_schema.columns c
                     WHERE c.table_schema = 'public' AND c.table_name = t.table_name AND c.column_name = 'trader_id') AS has_trader
       FROM information_schema.tables t
      WHERE t.table_schema = 'public' AND t.table_type = 'BASE TABLE'
      ORDER BY t.table_name`,
  );
  const out: Record<string, number> = {};
  for (const { table_name: t, has_trader } of tables) {
    let sql: string;
    let args: unknown[];
    // Stripe event ids only (lib/billing/webhook.ts): no trader data to count.
    if (t === "stripe_events") continue;
    if (t === "traders") [sql, args] = [`SELECT count(*)::int AS n FROM traders WHERE id = $1`, [traderId]];
    else if (has_trader) [sql, args] = [`SELECT count(*)::int AS n FROM "${t}" WHERE trader_id = $1`, [traderId]];
    else if (t === "share_links") [sql, args] = [`SELECT count(*)::int AS n FROM share_links WHERE report_id = ANY($1::uuid[])`, [reportIds]];
    else throw new Error(`table ${t} has no trader_id: teach countTraderRows (and delete-all) about it`);
    const { rows } = await db.$client.query<{ n: number }>(sql, args);
    out[t] = rows[0].n;
  }
  return out;
}
