import { createHash } from "node:crypto";
import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { createDb, type Db } from "@/db";
import { LocalKeyWrapper } from "@/lib/crypto";
import {
  createShareLink,
  findSharedReport,
  hashShareToken,
  isShareToken,
  listShareLinks,
  newShareToken,
  revokeShareLink,
} from "@/lib/share";
import { seedReport, seedTraderEverywhere } from "@/test/seed";

let db: Db;
let close: () => Promise<void>;
const wrapper = new LocalKeyWrapper(Buffer.alloc(32, 0x5a));

beforeAll(() => {
  ({ db, close } = createDb(inject("databaseUrl")));
});
afterAll(async () => {
  await close();
});

describe("share tokens", () => {
  it("are 32 random bytes in base64url, and only their SHA-256 is stored", async () => {
    const t = newShareToken();
    expect(t).toMatch(/^[A-Za-z0-9_-]{43}$/);
    expect(Buffer.from(t, "base64url")).toHaveLength(32);
    expect(newShareToken()).not.toBe(t);
    expect(isShareToken(t)).toBe(true);
    expect(isShareToken(`${t}=`)).toBe(false);
    expect(hashShareToken(t)).toEqual(createHash("sha256").update(t).digest());
    expect(hashShareToken(t)).toHaveLength(32);
    // Known answer: SHA-256("abc").
    expect(hashShareToken("abc").toString("hex")).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");

    const { trader, ready } = await seedTraderEverywhere(db, wrapper);
    const created = await createShareLink(db, trader.id, ready.id);
    expect(created).not.toBeNull();
    const { rows } = await db.$client.query<{ token_hash: Buffer }>("SELECT token_hash FROM share_links WHERE id = $1", [created!.id]);
    expect(rows[0].token_hash.equals(hashShareToken(created!.token))).toBe(true);
    const { rows: leaked } = await db.$client.query(
      "SELECT 1 FROM share_links WHERE position(convert_to($1, 'UTF8') in token_hash) > 0",
      [created!.token],
    );
    expect(leaked).toHaveLength(0);
  });
});

describe("share links", () => {
  it("resolve to the report until revoked; revoked and unknown tokens find nothing", async () => {
    const { trader, ready } = await seedTraderEverywhere(db, wrapper);
    const link = (await createShareLink(db, trader.id, ready.id))!;
    expect((await findSharedReport(db, link.token))?.id).toBe(ready.id);
    expect((await listShareLinks(db, trader.id, ready.id)).map((l) => l.id)).toContain(link.id);

    expect(await revokeShareLink(db, trader.id, link.id)).toBe(true);
    expect(await findSharedReport(db, link.token)).toBeNull();
    expect((await listShareLinks(db, trader.id, ready.id)).map((l) => l.id)).not.toContain(link.id);
    expect(await revokeShareLink(db, trader.id, link.id)).toBe(false);

    expect(await findSharedReport(db, newShareToken())).toBeNull();
    expect(await findSharedReport(db, "short")).toBeNull();
  });

  it("only the owner can create or revoke, and only for a ready report", async () => {
    const a = await seedTraderEverywhere(db, wrapper);
    const b = await seedTraderEverywhere(db, wrapper);
    expect(await createShareLink(db, b.trader.id, a.ready.id)).toBeNull();
    expect(await createShareLink(db, a.trader.id, a.held.id)).toBeNull();
    const pending = await seedReport(db, wrapper, a.trader.id, "pending");
    expect(await createShareLink(db, a.trader.id, pending.id)).toBeNull();

    const link = (await createShareLink(db, a.trader.id, a.ready.id))!;
    expect(await revokeShareLink(db, b.trader.id, link.id)).toBe(false);
    expect((await findSharedReport(db, link.token))?.id).toBe(a.ready.id);
    expect(await listShareLinks(db, b.trader.id, a.ready.id)).toEqual([]);
  });
});
