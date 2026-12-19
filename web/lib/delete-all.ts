/**
 * Delete all of a trader's data (spec §8.7): every row in every table, in one
 * transaction, then the auth user.
 *
 * Rows are deleted child-first by explicit statements, so this doesn't depend
 * on every foreign key cascading; the final DELETE of the trader row also
 * cascades into any table added later with a trader_id foreign key.
 *
 * Order of the two steps: the database goes first. If the auth provider then
 * fails, the trader is left with an empty account they can delete again (a
 * fresh trader row appears at their next sign-in); the other order could leave
 * data behind with no way to sign in and remove it.
 */
import { eq, inArray } from "drizzle-orm";
import type { Db } from "@/db";
import * as s from "@/db/schema";
import type { AuthUserDirectory } from "@/lib/auth/users";

export async function deleteTraderData(db: Db, traderId: string): Promise<void> {
  await db.transaction(async (tx) => {
    const reportIds = tx.select({ id: s.reports.id }).from(s.reports).where(eq(s.reports.traderId, traderId));
    await tx.delete(s.shareLinks).where(inArray(s.shareLinks.reportId, reportIds));
    await tx.delete(s.jobs).where(eq(s.jobs.traderId, traderId));
    await tx.delete(s.fills).where(eq(s.fills.traderId, traderId));
    await tx.delete(s.plans).where(eq(s.plans.traderId, traderId));
    await tx.delete(s.reports).where(eq(s.reports.traderId, traderId));
    await tx.delete(s.uploads).where(eq(s.uploads.traderId, traderId));
    await tx.delete(s.accounts).where(eq(s.accounts.traderId, traderId));
    await tx.delete(s.columnMaps).where(eq(s.columnMaps.traderId, traderId));
    await tx.delete(s.traders).where(eq(s.traders.id, traderId));
  });
}

/** Delete the trader's data, then their auth user. */
export async function deleteAllForTrader(
  db: Db,
  trader: { id: string; clerkUserId: string },
  users: AuthUserDirectory,
): Promise<void> {
  await deleteTraderData(db, trader.id);
  await users.deleteUser(trader.clerkUserId);
}
