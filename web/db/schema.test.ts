import { eq, sql } from "drizzle-orm";
import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { LocalKeyWrapper, decryptJson } from "@/lib/crypto";
import { insertFill, readFillPayload } from "@/lib/fills";
import { createDb, type Db } from "./index";
import * as s from "./schema";

let db: Db;
let close: () => Promise<void>;
const wrapper = new LocalKeyWrapper(Buffer.alloc(32, 0x5a));

beforeAll(() => {
  ({ db, close } = createDb(inject("databaseUrl")));
});
afterAll(async () => {
  await close();
});

async function seedTrader(tag: string) {
  const [trader] = await db
    .insert(s.traders)
    .values({ clerkUserId: `user_${tag}_${crypto.randomUUID()}` })
    .returning();
  const [account] = await db
    .insert(s.accounts)
    .values({
      traderId: trader.id,
      externalName: "APEX-123456-07",
      kind: "eval",
      commissionPerSide: "0.35",
      drawdownLimit: "2000.00",
      drawdownType: "eod",
    })
    .returning();
  const [upload] = await db
    .insert(s.uploads)
    .values({ traderId: trader.id, platform: "tradovate", sourceTz: "America/New_York", status: "received" })
    .returning();
  return { trader, account, upload };
}

describe("fills", () => {
  it("test_fill_payload_not_plaintext", async () => {
    const { account, upload } = await seedTrader("fill");
    const payload = {
      account: "APEX-123456-07",
      symbol: "MESH6",
      side: "Buy",
      qty: 3,
      price: "5012.25",
      timestamp: "2026-03-02T09:31:07-05:00",
    };
    const fill = await insertFill(db, wrapper, {
      uploadId: upload.id,
      accountId: account.id,
      payload,
      fingerprint: "fp-test-0001",
      fillId: "123987",
    });

    // Read the stored bytes straight from Postgres, bypassing the app layer.
    const { rows } = await db.$client.query<{ payload_enc: Buffer }>(
      "SELECT payload_enc FROM fills WHERE id = $1",
      [fill.id],
    );
    const raw = rows[0].payload_enc;
    expect(Buffer.isBuffer(raw)).toBe(true);
    expect(raw[0]).toBe(0x01); // envelope version, see docs/encryption-format.md

    const rawText = raw.toString("latin1");
    for (const needle of [JSON.stringify(payload), "APEX-123456-07", "MESH6", "5012.25", "2026-03-02", "Buy"]) {
      expect(rawText).not.toContain(needle);
    }
    // And the database can't find it by text search either.
    const { rows: hits } = await db.$client.query(
      "SELECT 1 FROM fills WHERE position('APEX'::bytea in payload_enc) > 0 OR encode(payload_enc, 'escape') LIKE '%MESH6%'",
    );
    expect(hits).toHaveLength(0);

    // The app (holding the key) gets the payload back intact.
    expect(await readFillPayload(fill, wrapper)).toEqual(payload);
    expect(await decryptJson(raw, wrapper)).toEqual(payload);
  });
});

describe("schema", () => {
  const expected: Record<string, string[]> = {
    traders: ["id", "clerk_user_id", "tz", "stated_stop_pts", "level"],
    accounts: ["id", "trader_id", "external_name", "kind", "commission_per_side", "drawdown_limit", "drawdown_type"],
    uploads: ["id", "trader_id", "platform", "source_tz", "status", "warnings", "created_at"],
    fills: ["id", "upload_id", "account_id", "payload_enc", "fingerprint", "fill_id"],
    reports: ["id", "trader_id", "kind", "engine_result_enc", "report_json", "status", "created_at"],
    plans: ["id", "trader_id", "cycle_no", "rules", "targets", "adopted_at"],
    jobs: ["id", "kind", "payload", "status", "attempts", "error"],
    share_links: ["id", "report_id", "token", "revoked_at"],
  };

  async function columns() {
    const { rows } = await db.$client.query<{ table_name: string; column_name: string; data_type: string; udt_name: string }>(
      "SELECT table_name, column_name, data_type, udt_name FROM information_schema.columns WHERE table_schema = 'public'",
    );
    return rows;
  }

  it("has exactly the planned tables and columns", async () => {
    const rows = await columns();
    const actual: Record<string, string[]> = {};
    for (const r of rows) (actual[r.table_name] ??= []).push(r.column_name);
    delete actual.__drizzle_migrations;
    expect(Object.keys(actual).sort()).toEqual(Object.keys(expected).sort());
    for (const [table, cols] of Object.entries(expected)) {
      expect(actual[table].sort(), table).toEqual([...cols].sort());
    }
  });

  it("stores money and points as numeric, secrets as bytea, json as jsonb", async () => {
    const type = new Map((await columns()).map((r) => [`${r.table_name}.${r.column_name}`, r.udt_name]));
    for (const c of ["accounts.commission_per_side", "accounts.drawdown_limit", "traders.stated_stop_pts"]) {
      expect(type.get(c), c).toBe("numeric");
    }
    for (const c of ["fills.payload_enc", "reports.engine_result_enc"]) expect(type.get(c), c).toBe("bytea");
    for (const c of ["uploads.warnings", "reports.report_json", "plans.rules", "plans.targets", "jobs.payload"]) {
      expect(type.get(c), c).toBe("jsonb");
    }
  });

  it("keeps money exact", async () => {
    const { account } = await seedTrader("money");
    await db.update(s.accounts).set({ commissionPerSide: "0.1" }).where(eq(s.accounts.id, account.id));
    const [{ total }] = await db
      .select({ total: sql<string>`(${s.accounts.commissionPerSide} * 3)::text` })
      .from(s.accounts)
      .where(eq(s.accounts.id, account.id));
    expect(total).toBe("0.3000"); // a float column would give 0.30000000000000004
  });

  it("rejects unknown account kinds and drawdown types", async () => {
    const { trader } = await seedTrader("enum");
    await expect(
      db.$client.query("INSERT INTO accounts (trader_id, external_name, kind, commission_per_side) VALUES ($1, 'x', 'funded-ish', 0)", [trader.id]),
    ).rejects.toThrow();
    await expect(
      db.$client.query(
        "INSERT INTO accounts (trader_id, external_name, kind, commission_per_side, drawdown_limit, drawdown_type) VALUES ($1, 'y', 'eval', 0, 100, 'weekly')",
        [trader.id],
      ),
    ).rejects.toThrow();
  });

  it("requires a drawdown type exactly when a drawdown limit is set", async () => {
    const { trader } = await seedTrader("dd");
    await expect(
      db.insert(s.accounts).values({ traderId: trader.id, externalName: "a", kind: "eval", commissionPerSide: "0", drawdownLimit: "500" }),
    ).rejects.toThrow();
    await expect(
      db.insert(s.accounts).values({ traderId: trader.id, externalName: "b", kind: "live", commissionPerSide: "0", drawdownType: "eod" }),
    ).rejects.toThrow();
  });

  it("rejects duplicate account names for one trader", async () => {
    const { trader } = await seedTrader("dup");
    await expect(
      db.insert(s.accounts).values({ traderId: trader.id, externalName: "APEX-123456-07", kind: "sim", commissionPerSide: "0" }),
    ).rejects.toThrow();
  });

  it("deleting a trader deletes all of their data", async () => {
    const { trader, account, upload } = await seedTrader("delete");
    await insertFill(db, wrapper, { uploadId: upload.id, accountId: account.id, payload: { a: 1 }, fingerprint: "fp-del" });
    const [report] = await db.insert(s.reports).values({ traderId: trader.id, kind: "initial", status: "queued" }).returning();
    await db.insert(s.shareLinks).values({ reportId: report.id, token: crypto.randomUUID() });
    await db.insert(s.plans).values({ traderId: trader.id, cycleNo: 1, rules: [], targets: [] });

    await db.delete(s.traders).where(eq(s.traders.id, trader.id));

    for (const [table, where] of [
      ["accounts", `trader_id = '${trader.id}'`],
      ["uploads", `trader_id = '${trader.id}'`],
      ["fills", `upload_id = '${upload.id}'`],
      ["reports", `trader_id = '${trader.id}'`],
      ["share_links", `report_id = '${report.id}'`],
      ["plans", `trader_id = '${trader.id}'`],
    ]) {
      const { rows } = await db.$client.query(`SELECT 1 FROM ${table} WHERE ${where}`);
      expect(rows, table).toHaveLength(0);
    }
  });
});
