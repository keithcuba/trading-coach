import type { Db } from "@/db";
import { traders, type Trader } from "@/db/schema";

/** The trader row for an auth user id, created on first sight. Reads first: only the first request writes. */
export async function findOrCreateTrader(db: Db, userId: string): Promise<Trader> {
  const find = () => db.query.traders.findFirst({ where: (t, { eq }) => eq(t.clerkUserId, userId) });
  const existing = await find();
  if (existing) return existing;
  const [created] = await db
    .insert(traders)
    .values({ clerkUserId: userId })
    .onConflictDoNothing({ target: traders.clerkUserId })
    .returning();
  // Null when a concurrent first request inserted the row between our read and write.
  const trader = created ?? (await find());
  if (!trader) throw new Error("trader row missing after insert");
  return trader;
}
