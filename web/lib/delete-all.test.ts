import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { createDb, type Db } from "@/db";
import { TestUserDirectory, type AuthUserDirectory } from "@/lib/auth/users";
import { LocalKeyWrapper } from "@/lib/crypto";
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
    const bystanderBefore = await countTraderRows(db, bystander.trader.id, bystanderReports);

    const users = new TestUserDirectory();
    await deleteAllForTrader(db, victim.trader, users);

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
    await expect(deleteAllForTrader(db, t.trader, failing)).rejects.toThrow("clerk down");
    // The data is gone even so (database first); the retry only has the auth user left to delete.
    for (const n of Object.values(await countTraderRows(db, t.trader.id, ids))) expect(n).toBe(0);
    const users = new TestUserDirectory();
    await deleteAllForTrader(db, t.trader, users);
    expect(users.deleted).toEqual([t.trader.clerkUserId]);
  });
});
