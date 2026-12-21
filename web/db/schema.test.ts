import { createHash } from "node:crypto";
import { eq, sql } from "drizzle-orm";
import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { LocalKeyWrapper, decryptJson } from "@/lib/crypto";
import { insertFill, readFillPayload } from "@/lib/fills";
import { findOrCreateTrader } from "@/lib/traders";
import * as enums from "./enums";
import { createDb, type Db } from "./index";
import * as s from "./schema";

let db: Db;
let close: () => Promise<void>;
const wrapper = new LocalKeyWrapper(Buffer.alloc(32, 0x5a));
const fp = (seed: string) => createHash("sha256").update(seed).digest("hex"); // stands in for the HMAC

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
    .values({ traderId: trader.id, platform: "tradovate", sourceTz: "America/New_York" })
    .returning();
  return { trader, account, upload };
}

describe("fills", () => {
  it("test_fill_payload_not_plaintext", async () => {
    const { trader, account, upload } = await seedTrader("fill");
    const payload = {
      account: "APEX-123456-07",
      symbol: "MESH6",
      side: "Buy",
      qty: 3,
      price: "5012.25",
      timestamp: "2026-03-02T09:31:07-05:00",
    };
    const fill = await insertFill(db, wrapper, {
      traderId: trader.id,
      uploadId: upload.id,
      accountId: account.id,
      payload,
      fingerprint: fp("fill-1"),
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

    // The app (holding the key) gets the payload back intact, with the row's context.
    expect(await readFillPayload(fill, wrapper)).toEqual(payload);
    expect(await decryptJson(raw, wrapper, { table: "fills", traderId: trader.id })).toEqual(payload);
  });

  it("an envelope moved to another trader's row does not decrypt", async () => {
    const a = await seedTrader("swap-a");
    const b = await seedTrader("swap-b");
    const fa = await insertFill(db, wrapper, {
      traderId: a.trader.id, uploadId: a.upload.id, accountId: a.account.id, payload: { secret: "A" }, fingerprint: fp("a"),
    });
    const fb = await insertFill(db, wrapper, {
      traderId: b.trader.id, uploadId: b.upload.id, accountId: b.account.id, payload: { secret: "B" }, fingerprint: fp("b"),
    });
    await db.update(s.fills).set({ payloadEnc: fa.payloadEnc }).where(eq(s.fills.id, fb.id));
    const [moved] = await db.select().from(s.fills).where(eq(s.fills.id, fb.id));
    await expect(readFillPayload(moved, wrapper)).rejects.toThrow();
  });

  it("refuses a fill whose account or upload belongs to another trader", async () => {
    const a = await seedTrader("xt-a");
    const b = await seedTrader("xt-b");
    const base = { payload: { x: 1 }, fingerprint: fp("xt") };
    await expect(
      insertFill(db, wrapper, { ...base, traderId: a.trader.id, uploadId: a.upload.id, accountId: b.account.id }),
    ).rejects.toThrow();
    await expect(
      insertFill(db, wrapper, { ...base, traderId: a.trader.id, uploadId: b.upload.id, accountId: a.account.id }),
    ).rejects.toThrow();
    // Claiming to be trader b doesn't help either: then a's upload or account doesn't match.
    await expect(
      insertFill(db, wrapper, { ...base, traderId: b.trader.id, uploadId: a.upload.id, accountId: b.account.id }),
    ).rejects.toThrow();
    await expect(
      insertFill(db, wrapper, { ...base, traderId: a.trader.id, uploadId: a.upload.id, accountId: a.account.id }),
    ).resolves.toBeTruthy();
  });

  it("requires the fingerprint to be a 64-char lowercase hex HMAC", async () => {
    const { trader, account, upload } = await seedTrader("fp");
    for (const bad of ["fp-test", fp("x").toUpperCase(), fp("x").slice(1)]) {
      await expect(
        insertFill(db, wrapper, { traderId: trader.id, uploadId: upload.id, accountId: account.id, payload: {}, fingerprint: bad }),
        bad,
      ).rejects.toThrow();
    }
  });
});

describe("schema", () => {
  const expected: Record<string, string[]> = {
    traders: [
      "id",
      "clerk_user_id",
      "tz",
      "platform",
      "default_commission_per_side",
      "stated_stop_pts",
      "risk_per_trade_usd",
      "reward_r",
      "level",
      "plan_status",
      "stripe_customer_id",
      "stripe_subscription_id",
      "stripe_checkout_session_id",
      "plan_updated_at",
      "plan_past_due_at",
    ],
    accounts: ["id", "trader_id", "external_name", "kind", "commission_per_side", "drawdown_limit", "drawdown_type"],
    uploads: ["id", "trader_id", "platform", "source_tz", "status", "warnings", "created_at"],
    fills: ["id", "trader_id", "upload_id", "account_id", "payload_enc", "fingerprint", "fill_id"],
    orders: ["id", "trader_id", "upload_id", "account_id", "payload_enc"],
    reports: ["id", "trader_id", "kind", "engine_result_enc", "report_enc", "status", "created_at"],
    plans: ["id", "trader_id", "cycle_no", "plan_enc", "source_report_id", "adopted_at", "progress_enc", "progress_at", "cycle_report_id"],
    jobs: ["id", "trader_id", "kind", "payload", "status", "attempts", "locked_at", "error", "created_at"],
    share_links: ["id", "report_id", "token_hash", "created_at", "revoked_at"],
    column_maps: ["id", "trader_id", "name", "map", "created_at"],
    stripe_events: ["id", "type", "processed_at"],
  };

  async function columns() {
    const { rows } = await db.$client.query<{ table_name: string; column_name: string; udt_name: string; is_nullable: string }>(
      "SELECT table_name, column_name, udt_name, is_nullable FROM information_schema.columns WHERE table_schema = 'public'",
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
    for (const c of [
      "accounts.commission_per_side",
      "accounts.drawdown_limit",
      "traders.stated_stop_pts",
      "traders.risk_per_trade_usd",
      "traders.reward_r",
      "traders.default_commission_per_side",
    ]) {
      expect(type.get(c), c).toBe("numeric");
    }
    for (const c of ["fills.payload_enc", "orders.payload_enc", "reports.engine_result_enc", "reports.report_enc", "plans.plan_enc", "plans.progress_enc", "share_links.token_hash"]) {
      expect(type.get(c), c).toBe("bytea");
    }
    for (const c of ["uploads.warnings", "jobs.payload", "column_maps.map"]) {
      expect(type.get(c), c).toBe("jsonb");
    }
    expect(type.get("jobs.id")).toBe("int8");
    expect(type.get("jobs.locked_at")).toBe("timestamptz");
  });

  it("defines every Postgres enum from db/enums.ts, value for value", async () => {
    const { rows } = await db.$client.query<{ typname: string; labels: string[] }>(
      `SELECT t.typname, array_agg(e.enumlabel::text ORDER BY e.enumsortorder) AS labels
         FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid GROUP BY t.typname`,
    );
    const actual = Object.fromEntries(rows.map((r) => [r.typname, r.labels]));
    expect(actual).toEqual({
      trader_level: [...enums.TRADER_LEVELS],
      account_kind: [...enums.ACCOUNT_KINDS],
      drawdown_type: [...enums.DRAWDOWN_TYPES],
      report_kind: [...enums.REPORT_KINDS],
      platform: [...enums.PLATFORMS],
      upload_status: [...enums.UPLOAD_STATUSES],
      report_status: [...enums.REPORT_STATUSES],
      job_status: [...enums.JOB_STATUSES],
      plan_status: [...enums.PLAN_STATUSES],
    });
    // The words the worker writes (docs/worker-contract.md, progress.md "Ruling (integration)").
    expect(actual.account_kind).toEqual(["live", "eval", "funded", "sim"]);
    expect(actual.drawdown_type).toEqual(["eod", "intraday_trailing", "static"]);
    expect(actual.upload_status).toEqual(["pending", "parsed", "failed"]);
    expect(actual.report_status).toEqual(["pending", "ready", "held", "failed"]);
    expect(actual.job_status).toEqual(["queued", "running", "done", "failed"]);
  });

  it("has the indexes the worker and cascades need", async () => {
    const { rows } = await db.$client.query<{ indexname: string; indexdef: string }>(
      "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'",
    );
    const defs = new Map(rows.map((r) => [r.indexname, r.indexdef]));
    for (const name of [
      "uploads_trader_idx",
      "reports_trader_idx",
      "fills_upload_idx",
      "fills_trader_idx",
      "orders_upload_idx",
      "orders_trader_idx",
      "share_links_report_idx",
      "jobs_trader_idx",
      "jobs_queued_idx",
    ]) {
      expect(defs.has(name), name).toBe(true);
    }
    expect(defs.get("jobs_queued_idx")).toMatch(/WHERE \(status = 'queued'::job_status\)/);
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

  it("accepts funded accounts and static drawdown; rejects unknown kinds and types", async () => {
    const { trader } = await seedTrader("enum");
    await expect(
      db.$client.query(
        "INSERT INTO accounts (trader_id, external_name, kind, commission_per_side, drawdown_limit, drawdown_type) VALUES ($1, 'f', 'funded', 0.5, 2500, 'static')",
        [trader.id],
      ),
    ).resolves.toBeTruthy();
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

  it("status columns default to their first word and refuse words outside the contract", async () => {
    const { trader, upload } = await seedTrader("status");
    expect(upload.status).toBe("pending");
    const [report] = await db.insert(s.reports).values({ traderId: trader.id, kind: "initial" }).returning();
    expect(report.status).toBe("pending");
    const [job] = await db.insert(s.jobs).values({ traderId: trader.id, kind: "report" }).returning();
    expect(job.status).toBe("queued");
    expect(job.payload).toEqual({});
    await expect(db.$client.query("UPDATE uploads SET status = 'received' WHERE id = $1", [upload.id])).rejects.toThrow();
    await expect(db.$client.query("UPDATE reports SET status = 'queued' WHERE id = $1", [report.id])).rejects.toThrow();
    await expect(db.$client.query("UPDATE jobs SET status = 'pending' WHERE id = $1", [job.id])).rejects.toThrow();
  });

  it("numbers jobs in insertion order and holds a lease exactly while running", async () => {
    const { trader } = await seedTrader("jobs");
    const [a] = await db.insert(s.jobs).values({ traderId: trader.id, kind: "report" }).returning();
    const [b] = await db.insert(s.jobs).values({ traderId: trader.id, kind: "report" }).returning();
    expect(typeof a.id).toBe("number");
    expect(b.id).toBeGreaterThan(a.id);
    // running needs locked_at; anything else must not have it.
    await expect(db.$client.query("UPDATE jobs SET status = 'running' WHERE id = $1", [a.id])).rejects.toThrow();
    await expect(db.$client.query("UPDATE jobs SET locked_at = now() WHERE id = $1", [a.id])).rejects.toThrow();
    await db.$client.query("UPDATE jobs SET status = 'running', locked_at = now(), attempts = attempts + 1 WHERE id = $1", [a.id]);
    await expect(db.$client.query("UPDATE jobs SET status = 'done' WHERE id = $1", [a.id])).rejects.toThrow();
    await db.$client.query("UPDATE jobs SET status = 'done', locked_at = NULL WHERE id = $1", [a.id]);
  });

  it("leaves traders.level null by default so the engine decides", async () => {
    const { trader } = await seedTrader("level");
    expect(trader.level).toBeNull();
    expect(trader.tz).toBe("America/New_York");
    expect(trader.platform).toBeNull();
    expect(trader.defaultCommissionPerSide).toBeNull();
  });

  it("stores share tokens only as 32-byte hashes", async () => {
    const { trader } = await seedTrader("share");
    const [report] = await db.insert(s.reports).values({ traderId: trader.id, kind: "initial" }).returning();
    const tokenHash = createHash("sha256").update("token").digest();
    await db.insert(s.shareLinks).values({ reportId: report.id, tokenHash });
    await expect(db.insert(s.shareLinks).values({ reportId: report.id, tokenHash: Buffer.from("plain-token") })).rejects.toThrow();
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

  it("deleting a trader deletes all of their data, jobs included", async () => {
    const { trader, account, upload } = await seedTrader("delete");
    await insertFill(db, wrapper, { traderId: trader.id, uploadId: upload.id, accountId: account.id, payload: { a: 1 }, fingerprint: fp("del") });
    const [report] = await db.insert(s.reports).values({ traderId: trader.id, kind: "initial" }).returning();
    await db.insert(s.shareLinks).values({ reportId: report.id, tokenHash: createHash("sha256").update(trader.id).digest() });
    await db.insert(s.plans).values({ traderId: trader.id, cycleNo: 1, planEnc: Buffer.from("x"), sourceReportId: report.id });
    await db.insert(s.jobs).values({ traderId: trader.id, kind: "report", payload: { report_id: report.id } });
    await db.insert(s.columnMaps).values({ traderId: trader.id, name: "My broker", map: { account: "Account" } });

    await db.delete(s.traders).where(eq(s.traders.id, trader.id));

    for (const [table, where] of [
      ["accounts", `trader_id = '${trader.id}'`],
      ["uploads", `trader_id = '${trader.id}'`],
      ["fills", `upload_id = '${upload.id}'`],
      ["reports", `trader_id = '${trader.id}'`],
      ["share_links", `report_id = '${report.id}'`],
      ["plans", `trader_id = '${trader.id}'`],
      ["jobs", `trader_id = '${trader.id}'`],
      ["column_maps", `trader_id = '${trader.id}'`],
    ]) {
      const { rows } = await db.$client.query(`SELECT 1 FROM ${table} WHERE ${where}`);
      expect(rows, table).toHaveLength(0);
    }
  });
});

describe("job lease SQL from docs/worker-contract.md", () => {
  it("claims FIFO, guards finishing by the lease, and requeues or fails stale jobs", async () => {
    const { trader } = await seedTrader("lease");
    const q = db.$client.query.bind(db.$client);
    await q("DELETE FROM jobs WHERE status = 'queued'"); // other tests' leftovers
    const ids: number[] = [];
    for (let i = 0; i < 3; i++) {
      const [j] = await db.insert(s.jobs).values({ traderId: trader.id, kind: "report", payload: { n: i } }).returning();
      ids.push(j.id);
    }
    const claim = () =>
      q<{ id: string; locked_at: Date; attempts: number }>(`
        UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = now()
         WHERE id = (SELECT id FROM jobs WHERE status = 'queued'
                      ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING id, trader_id, kind, payload, attempts, locked_at`);
    const first = (await claim()).rows[0];
    expect(Number(first.id)).toBe(ids[0]);

    // Finishing with a stale lease token changes nothing.
    // The lease token is the attempt number the claim returned (exact, unlike a timestamp).
    const done = (attempt: number) =>
      q(
        "UPDATE jobs SET status = 'done', locked_at = NULL, error = NULL WHERE id = $1 AND status = 'running' AND attempts = $2",
        [first.id, attempt],
      );

    // Expire the lease, then sweep: requeued while attempts remain.
    await q("UPDATE jobs SET locked_at = now() - interval '1 hour' WHERE id = $1", [first.id]);
    const sweep = (maxAttempts: number) =>
      q(
        `UPDATE jobs SET status = CASE WHEN attempts >= $1 THEN 'failed'::job_status ELSE 'queued'::job_status END,
                         locked_at = NULL,
                         error = CASE WHEN attempts >= $1 THEN 'lease_expired' ELSE error END
          WHERE status = 'running' AND locked_at < now() - $2::interval`,
        [maxAttempts, "10 minutes"],
      );
    expect((await sweep(3)).rowCount).toBe(1);
    const again = (await claim()).rows[0];
    expect(Number(again.id)).toBe(ids[0]);
    expect(again.attempts).toBe(2);

    // The first worker woke up: its token (attempt 1) is stale and changes nothing.
    expect((await done(first.attempts)).rowCount).toBe(0);
    // The lease holder finishes normally.
    expect((await done(again.attempts)).rowCount).toBe(1);

    // A stale job out of attempts is failed, not requeued.
    const next = (await claim()).rows[0];
    await q("UPDATE jobs SET locked_at = now() - interval '1 hour' WHERE id = $1", [next.id]);
    await sweep(1);
    const { rows } = await q<{ status: string; error: string; locked_at: Date | null }>(
      "SELECT status, error, locked_at FROM jobs WHERE id = $1",
      [next.id],
    );
    expect(rows[0]).toEqual({ status: "failed", error: "lease_expired", locked_at: null });
  });
});

describe("findOrCreateTrader", () => {
  it("creates the trader once, then only reads", async () => {
    const userId = `user_foc_${crypto.randomUUID()}`;
    const first = await findOrCreateTrader(db, userId);
    const second = await findOrCreateTrader(db, userId);
    expect(second.id).toBe(first.id);
    const { rows } = await db.$client.query("SELECT 1 FROM traders WHERE clerk_user_id = $1", [userId]);
    expect(rows).toHaveLength(1);
  });

  it("does not write when the trader exists", async () => {
    const userId = `user_ro_${crypto.randomUUID()}`;
    await findOrCreateTrader(db, userId);
    // A read-only transaction fails on any write, so this proves the second call only reads.
    await db.transaction(async (tx) => {
      await tx.execute(sql`SET TRANSACTION READ ONLY`);
      await expect(findOrCreateTrader(tx as unknown as Db, userId)).resolves.toMatchObject({ clerkUserId: userId });
    });
  });

  it("two concurrent first requests get the same trader", async () => {
    const userId = `user_race_${crypto.randomUUID()}`;
    const [a, b] = await Promise.all([findOrCreateTrader(db, userId), findOrCreateTrader(db, userId)]);
    expect(a.id).toBe(b.id);
  });
});
