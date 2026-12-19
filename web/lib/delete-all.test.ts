import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { createDb, type Db } from "@/db";
import { TestUserDirectory, type AuthUserDirectory } from "@/lib/auth/users";
import { LocalKeyWrapper } from "@/lib/crypto";
import { unconfiguredBilling, type BillingCustomers } from "@/lib/billing/customers";
import { deleteAllForTrader } from "@/lib/delete-all";
import { findSharedReport } from "@/lib/share";
import { countTraderRows, seedTraderEverywhere } from "@/test/seed";

let db: Db;
let close: () => Promise<void>;
const wrapper = new LocalKeyWrapper(Buffer.alloc(32, 0x5a));

beforeAll(() => {
  ({ db, close } = createDb(inject("databaseUrl")));
});
afterAll(async () => {
  await close();
});

/** Records every Stripe call, in order. */
const recording = () => {
  const calls: string[] = [];
  const billing: BillingCustomers & { calls: string[]; deleted: string[] } = {
    calls,
    get deleted() {
      return calls.filter((c) => c.startsWith("deleteCustomer ")).map((c) => c.slice("deleteCustomer ".length));
    },
    deleteCustomer: async (id) => void calls.push(`deleteCustomer ${id}`),
    cancelSubscription: async (id) => void calls.push(`cancelSubscription ${id}`),
    closeCheckoutSession: async (id) => void calls.push(`closeCheckoutSession ${id}`),
  };
  return billing;
};

const reportIdsOf = async (traderId: string) =>
  (await db.$client.query<{ id: string }>("SELECT id FROM reports WHERE trader_id = $1", [traderId])).rows.map((r) => r.id);

describe("delete all data", () => {
  it("removes every row for the trader across all tables and the auth user, and leaves other traders alone", async () => {
    const victim = await seedTraderEverywhere(db, wrapper);
    const bystander = await seedTraderEverywhere(db, wrapper);
    const victimReports = await reportIdsOf(victim.trader.id);
    const bystanderReports = await reportIdsOf(bystander.trader.id);

    const before = await countTraderRows(db, victim.trader.id, victimReports);
    // The seed really put a row in every table, so a 0 afterwards means something.
    for (const [table, n] of Object.entries(before)) expect(n, table).toBeGreaterThan(0);
    expect(Object.keys(before)).toContain("column_maps");
    expect(Object.keys(before)).toContain("orders");
    const bystanderBefore = await countTraderRows(db, bystander.trader.id, bystanderReports);

    const users = new TestUserDirectory();
    await deleteAllForTrader(db, victim.trader, users, recording());

    const after = await countTraderRows(db, victim.trader.id, victimReports);
    for (const [table, n] of Object.entries(after)) expect(n, table).toBe(0);
    expect(users.deleted).toEqual([victim.trader.clerkUserId]);
    expect(await findSharedReport(db, victim.token)).toBeNull();

    expect(await countTraderRows(db, bystander.trader.id, bystanderReports)).toEqual(bystanderBefore);
    expect((await findSharedReport(db, bystander.token))?.id).toBe(bystander.ready.id);
  });

  it("rolls nothing back when the auth provider fails, and can be run again", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const ids = await reportIdsOf(t.trader.id);
    const failing: AuthUserDirectory = { deleteUser: async () => Promise.reject(new Error("clerk down")) };
    await expect(deleteAllForTrader(db, t.trader, failing, recording())).rejects.toThrow("clerk down");
    // The data is gone even so (database first); the retry only has the auth user left to delete.
    for (const n of Object.values(await countTraderRows(db, t.trader.id, ids))) expect(n).toBe(0);
    const users = new TestUserDirectory();
    await deleteAllForTrader(db, t.trader, users, recording());
    expect(users.deleted).toEqual([t.trader.clerkUserId]);
  });
});

describe("delete all data: Stripe customer", () => {
  it("deletes the trader's Stripe customer first (which ends any subscription), then the data", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const cus = `cus_del_${crypto.randomUUID()}`;
    const { rows } = await db.$client.query(
      "UPDATE traders SET stripe_customer_id = $1, plan_status = 'active' WHERE id = $2 RETURNING id",
      [cus, t.trader.id],
    );
    expect(rows).toHaveLength(1);
    const billing = recording();
    await deleteAllForTrader(db, { ...t.trader, stripeCustomerId: cus }, new TestUserDirectory(), billing);
    expect(billing.deleted).toEqual([cus]);
    for (const n of Object.values(await countTraderRows(db, t.trader.id, await reportIdsOf(t.trader.id)))) expect(n).toBe(0);
  });

  it("keeps everything when Stripe fails, so the trader isn't left billed with no account", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const failing = { ...recording(), deleteCustomer: async () => Promise.reject(new Error("stripe down")) };
    const users = new TestUserDirectory();
    await expect(
      deleteAllForTrader(db, { ...t.trader, stripeCustomerId: "cus_fail" }, users, failing),
    ).rejects.toThrow("stripe down");
    expect(users.deleted).toEqual([]);
    expect((await countTraderRows(db, t.trader.id, await reportIdsOf(t.trader.id))).traders).toBe(1);
  });

  it("skips Stripe for a trader who never subscribed", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const billing = recording();
    await deleteAllForTrader(db, t.trader, new TestUserDirectory(), billing);
    expect(billing.deleted).toEqual([]);
  });

  it("closes the trader's open Checkout session first, so it can't be completed after the account is gone", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const billing = recording();
    await deleteAllForTrader(db, { ...t.trader, stripeCheckoutSessionId: "cs_open_1" }, new TestUserDirectory(), billing);
    expect(billing.calls).toEqual(["closeCheckoutSession cs_open_1"]);
    expect((await countTraderRows(db, t.trader.id, [])).traders).toBe(0);

    const u = await seedTraderEverywhere(db, wrapper);
    const both = recording();
    await deleteAllForTrader(
      db,
      { ...u.trader, stripeCheckoutSessionId: "cs_2", stripeCustomerId: `cus_${crypto.randomUUID()}` },
      new TestUserDirectory(),
      both,
    );
    expect(both.calls[0]).toBe("closeCheckoutSession cs_2");
    expect(both.calls[1]).toMatch(/^deleteCustomer cus_/);
  });

  it("keeps everything when the Checkout session can't be closed", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const failing = { ...recording(), closeCheckoutSession: async () => Promise.reject(new Error("stripe down")) };
    const users = new TestUserDirectory();
    await expect(deleteAllForTrader(db, { ...t.trader, stripeCheckoutSessionId: "cs_x" }, users, failing)).rejects.toThrow(
      "stripe down",
    );
    expect(users.deleted).toEqual([]);
    expect((await countTraderRows(db, t.trader.id, [])).traders).toBe(1);
  });

  it("refuses, deleting nothing, when the trader has Stripe state but Stripe isn't configured", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const users = new TestUserDirectory();
    await expect(
      deleteAllForTrader(db, { ...t.trader, stripeCustomerId: "cus_unreachable" }, users, unconfiguredBilling),
    ).rejects.toThrow(/not configured/);
    expect(users.deleted).toEqual([]);
    expect((await countTraderRows(db, t.trader.id, [])).traders).toBe(1);
    // A trader who never touched billing can still delete everything.
    await deleteAllForTrader(db, t.trader, users, unconfiguredBilling);
    expect(users.deleted).toEqual([t.trader.clerkUserId]);
  });

  it("also deletes a customer a webhook stored after the trader was read", async () => {
    const t = await seedTraderEverywhere(db, wrapper);
    const late = `cus_late_${crypto.randomUUID()}`;
    await db.$client.query("UPDATE traders SET stripe_customer_id = $1 WHERE id = $2", [late, t.trader.id]);
    const billing = recording();
    // `t.trader` is the row as read before the webhook stored the customer.
    await deleteAllForTrader(db, t.trader, new TestUserDirectory(), billing);
    expect(billing.deleted).toEqual([late]);
  });
});
