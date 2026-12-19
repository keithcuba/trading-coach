import { eq } from "drizzle-orm";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, inject, it, vi } from "vitest";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import type { Trader } from "@/db/schema";

// The actions use the app's auth and database doors; point them at a test trader and the test database.
const current: { trader: Trader | null; db: Db | null } = { trader: null, db: null };
vi.mock("@/lib/auth", () => ({
  requireTrader: async () => {
    if (!current.trader) throw new Error("NEXT_REDIRECT /sign-in");
    return current.trader;
  },
}));
vi.mock("@/db", async (orig) => ({ ...(await orig<typeof import("@/db")>()), getDb: () => current.db }));

const { analyzeUpload, previewUpload, saveColumnMap } = await import("./actions");

let close: () => Promise<void>;
beforeAll(() => {
  const made = createDb(inject("databaseUrl"));
  current.db = made.db;
  close = made.close;
});
afterAll(async () => {
  await close();
});

type Call = { url: string; body: FormData; token: string | null };
let calls: Call[];
let answers: { status: number; body: unknown }[];

beforeEach(async () => {
  calls = [];
  answers = [];
  vi.stubEnv("WORKER_URL", "http://worker.test");
  vi.stubEnv("WORKER_TOKEN", "tok-test");
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      calls.push({ url: String(url), body: init.body as FormData, token: new Headers(init.headers).get("x-worker-token") });
      const a = answers.shift() ?? { status: 500, body: { detail: "no answer queued" } };
      return new Response(JSON.stringify(a.body), { status: a.status, headers: { "content-type": "application/json" } });
    }),
  );
  const [t] = await current.db!
    .insert(s.traders)
    .values({ clerkUserId: `user_upload_${crypto.randomUUID()}`, defaultCommissionPerSide: "0.3950" })
    .returning();
  current.trader = t;
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

const csv = (name = "fills.csv") => new File(["a,b\n1,2\n"], name, { type: "text/csv" });
function form(fields: Record<string, string>, files: File[] = [csv()]): FormData {
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

const preview = {
  status: "ok",
  platform: "tradovate",
  files: [{ file: "fills.csv", platform: "tradovate" }],
  default_tz: "UTC",
  source_tz: "UTC",
  n_fills: 9,
  n_trades: 4,
  date_range: { from: "2026-03-02", to: "2026-03-06" },
  first_fill_at: "2026-03-02T09:35:10-05:00",
  last_fill_at: "2026-03-06T09:31:00-05:00",
  roots: ["MES", "MNQ"],
  accounts: ["SYN-EVAL-2", "SYN-SIM-1"],
  unreadable_rows: [],
  open_positions: [],
  tz_warning: null,
  warnings: [],
};
const header = ["Acct", "Instrument", "Action", "Qty", "Px", "When"];
const mapFields = {
  name: "My broker",
  header: JSON.stringify(header),
  account: "Acct",
  symbol: "Instrument",
  side: "Action",
  qty: "Qty",
  price: "Px",
  timestamp: "When",
  timestamp_format: "%m/%d/%Y %H:%M:%S",
  buy_values: "BOT",
  sell_values: "SLD",
};

describe("previewUpload", () => {
  it("validates files before calling the worker", async () => {
    expect(await previewUpload(form({ platform: "auto" }, []))).toEqual({ status: "error", message: "Choose at least one CSV file." });
    expect(await previewUpload(form({ platform: "auto" }, [new File(["x"], "f.xlsx")]))).toMatchObject({ status: "error" });
    expect(await previewUpload(form({ platform: "metatrader" }))).toMatchObject({ status: "error" });
    expect(await previewUpload(form({ platform: "auto", source_tz: "Mars/Base" }))).toMatchObject({ status: "error" });
    expect(calls).toHaveLength(0);
  });

  it("refuses a signed-out caller", async () => {
    current.trader = null;
    await expect(previewUpload(form({ platform: "auto" }))).rejects.toThrow(/sign-in/);
    expect(calls).toHaveLength(0);
  });

  it("sends the files with the token and returns the preview, flagging accounts the trader hasn't added", async () => {
    await current.db!.insert(s.accounts).values({ traderId: current.trader!.id, externalName: "SYN-SIM-1", kind: "sim", commissionPerSide: "0" });
    answers.push({ status: 200, body: preview });
    const res = await previewUpload(form({ platform: "auto", source_tz: "" }));
    expect(res).toEqual({ status: "ok", preview, newAccounts: ["SYN-EVAL-2"] });
    expect(calls[0].url).toBe("http://worker.test/preview");
    expect(calls[0].token).toBe("tok-test");
    expect(calls[0].body.get("platform")).toBe("auto");
    expect(calls[0].body.get("source_tz")).toBeNull();
  });

  it("re-previews with a chosen time zone", async () => {
    answers.push({ status: 200, body: { ...preview, source_tz: "America/Chicago" } });
    await previewUpload(form({ platform: "tradovate", source_tz: "America/Chicago" }));
    expect(calls[0].body.get("source_tz")).toBe("America/Chicago");
    expect(calls[0].body.get("platform")).toBe("tradovate");
  });

  it("an unknown format: offers the trader's saved maps that fit the header, never another trader's", async () => {
    const fits = await saveColumnMap(form(mapFields, []));
    await saveColumnMap(form({ ...mapFields, name: "Other columns", header: JSON.stringify([...header, "Ref"]), fill_id: "Ref" }, []));
    // another trader's map with the same columns
    const [other] = await current.db!.insert(s.traders).values({ clerkUserId: `user_other_${crypto.randomUUID()}` }).returning();
    await current.db!.insert(s.columnMaps).values({ traderId: other.id, name: "Theirs", map: {
      account: "Acct", symbol: "Instrument", side: "Action", qty: "Qty", price: "Px", timestamp: "When",
      timestamp_format: "%Y", side_values: { B: "B", S: "S" },
    } });

    answers.push({ status: 200, body: { status: "needs_mapping", file: "fills.csv", header, map_fields: { required: [], optional: [] } } });
    const res = await previewUpload(form({ platform: "auto" }));
    expect(fits.status).toBe("saved");
    expect(res).toEqual({
      status: "needs_mapping",
      header,
      savedMaps: [{ id: fits.status === "saved" ? fits.map.id : "", name: "My broker" }],
    });
  });

  it("previews with a saved map: sends platform mapped and the map JSON", async () => {
    const saved = await saveColumnMap(form(mapFields, []));
    if (saved.status !== "saved") throw new Error("not saved");
    answers.push({ status: 200, body: { ...preview, platform: "mapped", default_tz: "America/New_York", source_tz: "America/New_York" } });
    const res = await previewUpload(form({ platform: `map:${saved.map.id}` }));
    expect(res.status).toBe("ok");
    expect(calls[0].body.get("platform")).toBe("mapped");
    expect(JSON.parse(String(calls[0].body.get("column_map")))).toMatchObject({ account: "Acct", side_values: { BOT: "B", SLD: "S" } });
  });

  it("can't use another trader's map", async () => {
    const saved = await saveColumnMap(form(mapFields, []));
    if (saved.status !== "saved") throw new Error("not saved");
    const [other] = await current.db!.insert(s.traders).values({ clerkUserId: `user_x_${crypto.randomUUID()}` }).returning();
    current.trader = other;
    expect(await previewUpload(form({ platform: `map:${saved.map.id}` }))).toEqual({
      status: "error",
      message: "That saved column mapping no longer exists.",
    });
    expect(calls).toHaveLength(0);
  });

  it("shows worker errors without the worker's text", async () => {
    answers.push({ status: 422, body: { detail: "fills.csv: row 3 SYN-SIM-1 garbage" } });
    const res = await previewUpload(form({ platform: "auto" }));
    expect(res.status).toBe("error");
    expect(JSON.stringify(res)).not.toContain("SYN-SIM-1");
    answers.push({ status: 200, body: { status: "ok" } });
    expect(await previewUpload(form({ platform: "auto" }))).toMatchObject({ status: "error", message: expect.stringMatching(/isn't reachable/) });
  });
});

describe("the orders export", () => {
  const orders = (name = "orders.csv", body = "orderId,Account,Order ID\n") => new File([body], name, { type: "text/csv" });
  const withOrders = (fields: Record<string, string>, o: File) => {
    const fd = form(fields);
    fd.set("orders", o);
    return fd;
  };
  const summary = { file: "orders.csv", n_orders: 12, n_stop_orders: 4, accounts: ["SYN-EVAL-2"], unreadable_rows: [], warnings: [] };

  it("is sent to the worker's preview beside the fills and comes back summarised", async () => {
    answers.push({ status: 200, body: { ...preview, orders: summary } });
    const res = await previewUpload(withOrders({ platform: "auto" }, orders()));
    expect(res).toMatchObject({ status: "ok", preview: { orders: summary } });
    expect(calls[0].body.getAll("files")).toHaveLength(1);
    expect((calls[0].body.get("orders") as File).name).toBe("orders.csv");
  });

  it("is left out when the input is empty", async () => {
    answers.push({ status: 200, body: preview });
    const fd = form({ platform: "auto" });
    fd.set("orders", new File([], "", { type: "application/octet-stream" }));
    expect((await previewUpload(fd)).status).toBe("ok");
    expect(calls[0].body.get("orders")).toBeNull();
  });

  it("is checked before the worker is called", async () => {
    expect(await previewUpload(withOrders({ platform: "auto" }, orders("orders.xlsx")))).toEqual({
      status: "error",
      message: "The orders export isn't a .csv file. Export your orders as CSV.",
    });
    expect(await previewUpload(withOrders({ platform: "auto" }, orders("orders.csv", "")))).toEqual({
      status: "error",
      message: "The orders export is empty.",
    });
    expect(calls).toHaveLength(0);
  });

  it("a file that isn't an orders export: a fixed message that never names it", async () => {
    answers.push({ status: 422, body: { detail: "[orders] APEX-9 orders.csv: not a Tradovate orders export" } });
    const res = await previewUpload(withOrders({ platform: "auto" }, orders("APEX-9 orders.csv")));
    expect(res).toMatchObject({ status: "error", message: expect.stringMatching(/^The orders export isn't a Tradovate orders export/) });
    expect(JSON.stringify(res)).not.toContain("APEX");
  });

  it("is sent with the analyze call", async () => {
    answers.push({
      status: 200,
      body: {
        status: "queued", upload_id: "x", report_id: "7c9e6679-7425-40de-944b-e07fc1f90ae7", job_id: 1,
        platform: "tradovate", files: [], n_fills: 9, n_orders: 12, warnings: [],
      },
    });
    const res = await analyzeUpload(withOrders({ platform: "tradovate", preview_platform: "tradovate", source_tz: "UTC" }, orders()));
    expect(res).toEqual({ status: "queued", reportId: "7c9e6679-7425-40de-944b-e07fc1f90ae7" });
    expect(calls[0].url).toBe("http://worker.test/analyze");
    expect((calls[0].body.get("orders") as File).name).toBe("orders.csv");
  });
});

describe("saveColumnMap", () => {
  it("stores the ColumnMap JSON for the trader and refuses a duplicate name", async () => {
    const res = await saveColumnMap(form(mapFields, []));
    expect(res.status).toBe("saved");
    const rows = await current.db!.select().from(s.columnMaps).where(eq(s.columnMaps.traderId, current.trader!.id));
    expect(rows).toHaveLength(1);
    expect(rows[0].map).toEqual({
      account: "Acct",
      symbol: "Instrument",
      side: "Action",
      qty: "Qty",
      price: "Px",
      timestamp: "When",
      timestamp_format: "%m/%d/%Y %H:%M:%S",
      side_values: { BOT: "B", SLD: "S" },
    });
    expect(await saveColumnMap(form(mapFields, []))).toEqual({
      status: "invalid",
      errors: { name: "You already have a mapping with this name." },
    });
  });

  it("returns field errors and stores nothing for a bad mapping", async () => {
    const res = await saveColumnMap(form({ ...mapFields, qty: "" }, []));
    expect(res.status).toBe("invalid");
    expect(await current.db!.select().from(s.columnMaps).where(eq(s.columnMaps.traderId, current.trader!.id))).toHaveLength(0);
  });
});

describe("analyzeUpload", () => {
  const reportId = "7c9e6679-7425-40de-944b-e07fc1f90ae7";
  const queued = (uploadId: string) => ({
    status: "queued", upload_id: uploadId, report_id: reportId, job_id: 1, platform: "tradovate", files: [], n_fills: 9, warnings: [],
  });

  async function uploadsOf() {
    return current.db!.select().from(s.uploads).where(eq(s.uploads.traderId, current.trader!.id));
  }

  it("creates a pending upload with the confirmed time zone and platform, then queues", async () => {
    vi.mocked(fetch).mockImplementationOnce(async (url, init) => {
      const body = init!.body as FormData;
      calls.push({ url: String(url), body, token: null });
      return Response.json(queued(String(body.get("upload_id"))));
    });
    const res = await analyzeUpload(form({ platform: "auto", preview_platform: "tradovate", source_tz: "America/Chicago" }));
    expect(res).toEqual({ status: "queued", reportId });
    const [u] = await uploadsOf();
    expect(u).toMatchObject({ platform: "tradovate", sourceTz: "America/Chicago", status: "pending" });
    expect(calls[0].url).toBe("http://worker.test/analyze");
    expect(calls[0].body.get("upload_id")).toBe(u.id);
  });

  it("needs_accounts: shows the names with the profile's commission, then creates the accounts and retries the same upload", async () => {
    answers.push({ status: 200, body: { status: "needs_accounts", upload_id: "x", accounts: ["SYN-EVAL-2", "SYN-SIM-1"] } });
    const first = await analyzeUpload(form({ platform: "auto", preview_platform: "tradovate", source_tz: "UTC" }));
    expect(first).toMatchObject({ status: "needs_accounts", accounts: ["SYN-EVAL-2", "SYN-SIM-1"], defaultCommission: "0.395" });
    if (first.status !== "needs_accounts") throw new Error();
    const uploadId = first.uploadId;

    // A bad row: nothing created, worker not called, errors keyed by the row's position.
    const retryFields = {
      platform: "auto",
      upload_id: uploadId,
      "accounts.count": "2",
      "accounts.0.externalName": "SYN-EVAL-2",
      "accounts.0.kind": "eval",
      "accounts.0.commissionPerSide": "0.395",
      "accounts.0.drawdownLimit": "2,000",
      "accounts.0.drawdownType": "",
      "accounts.1.externalName": "SYN-SIM-1",
      "accounts.1.kind": "sim",
      "accounts.1.commissionPerSide": "0.395",
      "accounts.1.drawdownLimit": "",
      "accounts.1.drawdownType": "",
    };
    const bad = await analyzeUpload(form(retryFields));
    expect(bad).toMatchObject({ status: "needs_accounts", uploadId, errors: { 0: { drawdownType: expect.any(String) } } });
    if (bad.status !== "needs_accounts") throw new Error();
    expect(bad.errors?.[1]).toBeUndefined();
    expect(bad.values?.[0]).toMatchObject({ externalName: "SYN-EVAL-2", drawdownLimit: "2,000" });
    expect(calls).toHaveLength(1);
    expect(await current.db!.select().from(s.accounts).where(eq(s.accounts.traderId, current.trader!.id))).toHaveLength(0);

    answers.push({ status: 200, body: queued(uploadId) });
    const ok = await analyzeUpload(form({ ...retryFields, "accounts.0.drawdownType": "eod" }));
    expect(ok).toEqual({ status: "queued", reportId });
    expect(calls[1].body.get("upload_id")).toBe(uploadId);
    const accts = await current.db!.select().from(s.accounts).where(eq(s.accounts.traderId, current.trader!.id));
    expect(accts.map((a) => [a.externalName, a.kind, a.commissionPerSide, a.drawdownLimit, a.drawdownType]).sort()).toEqual([
      ["SYN-EVAL-2", "eval", "0.3950", "2000.00", "eod"],
      ["SYN-SIM-1", "sim", "0.3950", null, null],
    ]);
    expect(await uploadsOf()).toHaveLength(1);
  });

  it("marks the upload failed when the worker refuses the files", async () => {
    answers.push({ status: 422, body: { detail: "no readable fills in the upload" } });
    const res = await analyzeUpload(form({ platform: "auto", preview_platform: "auto", source_tz: "America/New_York" }));
    expect(res).toMatchObject({ status: "error", message: expect.stringMatching(/No readable fills/) });
    expect((await uploadsOf())[0].status).toBe("failed");
  });

  it("keeps the upload pending (and returns its id to retry) when the worker is down", async () => {
    answers.push({ status: 503, body: {} });
    const res = await analyzeUpload(form({ platform: "auto", preview_platform: "auto", source_tz: "America/New_York" }));
    const [u] = await uploadsOf();
    expect(res).toMatchObject({ status: "error", uploadId: u.id });
    expect(u.status).toBe("pending");
  });

  it("won't retry another trader's upload or one already processed", async () => {
    const [other] = await current.db!.insert(s.traders).values({ clerkUserId: `user_o_${crypto.randomUUID()}` }).returning();
    const [theirs] = await current.db!.insert(s.uploads).values({ traderId: other.id, platform: "auto", sourceTz: "UTC" }).returning();
    const [done] = await current.db!
      .insert(s.uploads)
      .values({ traderId: current.trader!.id, platform: "auto", sourceTz: "UTC", status: "parsed" })
      .returning();
    for (const id of [theirs.id, done.id]) {
      expect(await analyzeUpload(form({ platform: "auto", upload_id: id }))).toMatchObject({ status: "error" });
    }
    expect(await analyzeUpload(form({ platform: "auto", upload_id: "not-a-uuid" }))).toMatchObject({ status: "error" });
    expect(calls).toHaveLength(0);
  });

  it("accepts an exported account name longer than a typed one, and keys errors by row when names repeat", async () => {
    answers.push({ status: 200, body: { status: "needs_accounts", upload_id: "x", accounts: ["A"] } });
    const first = await analyzeUpload(form({ platform: "auto", preview_platform: "tradovate", source_tz: "UTC" }));
    if (first.status !== "needs_accounts") throw new Error();
    const longName = `SYN-${"X".repeat(150)}`;
    const row = (i: number, name: string, kind: string) => ({
      [`accounts.${i}.externalName`]: name,
      [`accounts.${i}.kind`]: kind,
      [`accounts.${i}.commissionPerSide`]: "0.35",
      [`accounts.${i}.drawdownLimit`]: "",
      [`accounts.${i}.drawdownType`]: "",
    });
    // Two rows with one name: each gets its own error entry.
    const dup = await analyzeUpload(
      form({ platform: "auto", upload_id: first.uploadId, "accounts.count": "2", ...row(0, "DUP", "bogus"), ...row(1, "DUP", "nope") }),
    );
    expect(dup).toMatchObject({ status: "needs_accounts", errors: { 0: { kind: expect.any(String) }, 1: { kind: expect.any(String) } } });

    answers.push({ status: 200, body: queued(first.uploadId) });
    const ok = await analyzeUpload(form({ platform: "auto", upload_id: first.uploadId, "accounts.count": "1", ...row(0, longName, "sim") }));
    expect(ok).toEqual({ status: "queued", reportId });
    const accts = await current.db!.select().from(s.accounts).where(eq(s.accounts.traderId, current.trader!.id));
    expect(accts.map((a) => a.externalName)).toEqual([longName]);
  });

  it("offers no retry when the worker says the upload is no longer pending (409) or gone (404)", async () => {
    for (const status of [409, 404]) {
      answers.push({ status, body: { detail: "upload is not pending" } });
      const res = await analyzeUpload(form({ platform: "auto", preview_platform: "auto", source_tz: "America/New_York" }));
      expect(res).toEqual({ status: "error", message: "This upload was already processed. Start a new upload." });
    }
  });

  it("a new upload deletes the trader's own day-old pending uploads that have no fills", async () => {
    const db = current.db!;
    const old = new Date(Date.now() - 2 * 24 * 3600 * 1000);
    const [stale] = await db.insert(s.uploads).values({ traderId: current.trader!.id, platform: "auto", sourceTz: "UTC", createdAt: old }).returning();
    const [recent] = await db.insert(s.uploads).values({ traderId: current.trader!.id, platform: "auto", sourceTz: "UTC" }).returning();
    const [parsed] = await db
      .insert(s.uploads)
      .values({ traderId: current.trader!.id, platform: "auto", sourceTz: "UTC", status: "parsed", createdAt: old })
      .returning();
    const [other] = await db.insert(s.traders).values({ clerkUserId: `user_s_${crypto.randomUUID()}` }).returning();
    const [theirs] = await db.insert(s.uploads).values({ traderId: other.id, platform: "auto", sourceTz: "UTC", createdAt: old }).returning();

    answers.push({ status: 503, body: {} });
    await analyzeUpload(form({ platform: "auto", preview_platform: "auto", source_tz: "America/New_York" }));
    const ids = (await uploadsOf()).map((u) => u.id);
    expect(ids).not.toContain(stale.id);
    expect(ids).toEqual(expect.arrayContaining([recent.id, parsed.id]));
    expect(ids).toHaveLength(3);
    expect(await db.query.uploads.findFirst({ where: (u, { eq }) => eq(u.id, theirs.id) })).toBeDefined();
  });

  it("refuses a missing or unknown source time zone", async () => {
    expect(await analyzeUpload(form({ platform: "auto", preview_platform: "auto", source_tz: "" }))).toMatchObject({ status: "error" });
    expect(await uploadsOf()).toHaveLength(0);
  });
});

describe("subscription gate (Stripe configured)", () => {
  const stripeEnv = { STRIPE_SECRET_KEY: "sk_test_x", STRIPE_WEBHOOK_SECRET: "whsec_x", STRIPE_PRICE_ID: "price_x", BILLING_DEPLOYMENT_ID: "test" };
  beforeEach(() => {
    for (const [k, v] of Object.entries(stripeEnv)) vi.stubEnv(k, v);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });
  const uploadsOf = () => current.db!.select().from(s.uploads).where(eq(s.uploads.traderId, current.trader!.id));
  const confirm = () => form({ platform: "auto", preview_platform: "tradovate", source_tz: "America/New_York" });

  it("the preview stays free", async () => {
    answers.push({ status: 200, body: preview });
    expect(await previewUpload(form({ platform: "auto", source_tz: "" }))).toMatchObject({ status: "ok" });
  });

  it("analyze needs an active subscription: nothing is stored and the worker isn't called", async () => {
    for (const planStatus of ["free", "past_due", "canceled"] as const) {
      current.trader = { ...current.trader!, planStatus };
      const res = await analyzeUpload(confirm());
      expect(res, planStatus).toEqual({ status: "error", message: expect.stringMatching(/subscription/i), needsSubscription: true });
    }
    // A retry of an earlier pending upload is gated too.
    const [pending] = await current.db!
      .insert(s.uploads)
      .values({ traderId: current.trader!.id, platform: "tradovate", sourceTz: "UTC" })
      .returning();
    expect(await analyzeUpload(form({ platform: "auto", upload_id: pending.id }))).toMatchObject({ needsSubscription: true });
    expect(calls).toHaveLength(0);
    expect(await uploadsOf()).toHaveLength(1);
  });

  it("reads the plan from the database row, so an active trader goes through", async () => {
    await current.db!.update(s.traders).set({ planStatus: "active" }).where(eq(s.traders.id, current.trader!.id));
    current.trader = (await current.db!.query.traders.findFirst({ where: (t, { eq }) => eq(t.id, current.trader!.id) }))!;
    answers.push({ status: 503, body: {} });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(await analyzeUpload(confirm())).not.toMatchObject({ needsSubscription: true });
    expect(calls).toHaveLength(1);
  });
});
