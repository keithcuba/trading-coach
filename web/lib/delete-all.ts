/**
 * Delete all of a trader's data (spec §8.7): every row in every table, in one
 * transaction, then the auth user.
 *
 * Rows are deleted child-first by explicit statements, so this doesn't depend
 * on every foreign key cascading; the final DELETE of the trader row also
 * cascades into any table added later with a trader_id foreign key.
 *
 * Order of the steps: Stripe goes first. The trader's last Checkout session is
 * closed (expired if open, so it can't be completed after the account is gone;
 * its subscription canceled if it was completed before the webhook arrived),
 * then their customer is deleted, which ends any subscription. If Stripe fails
 * nothing else has been deleted, so the trader can try again; the other order
 * could leave them billed with no account to cancel from. A Checkout that
 * completes anyway is ended by the webhook (lib/billing/webhook.ts, orphans). Then the database. If the auth
 * provider then fails, the trader is left with an empty account they can
 * delete again (a fresh trader row appears at their next sign-in); the other
 * order could leave data behind with no way to sign in and remove it.
 *
 * stripe_events holds event ids only, nothing linked to a trader, so it has no
 * rows to delete here.
 */
import { eq, inArray } from "drizzle-orm";
import type { Db } from "@/db";
import * as s from "@/db/schema";
import type { AuthUserDirectory } from "@/lib/auth/users";
import type { BillingCustomers } from "@/lib/billing/customers";

/** Returns the deleted trader row's Stripe customer, if the row existed. */
export async function deleteTraderData(db: Db, traderId: string): Promise<{ stripeCustomerId: string | null } | undefined> {
  return db.transaction(async (tx) => {
    const reportIds = tx.select({ id: s.reports.id }).from(s.reports).where(eq(s.reports.traderId, traderId));
    await tx.delete(s.shareLinks).where(inArray(s.shareLinks.reportId, reportIds));
    await tx.delete(s.jobs).where(eq(s.jobs.traderId, traderId));
    await tx.delete(s.fills).where(eq(s.fills.traderId, traderId));
    await tx.delete(s.orders).where(eq(s.orders.traderId, traderId));
    await tx.delete(s.plans).where(eq(s.plans.traderId, traderId));
    await tx.delete(s.reports).where(eq(s.reports.traderId, traderId));
    await tx.delete(s.uploads).where(eq(s.uploads.traderId, traderId));
    await tx.delete(s.accounts).where(eq(s.accounts.traderId, traderId));
    await tx.delete(s.columnMaps).where(eq(s.columnMaps.traderId, traderId));
    const [gone] = await tx
      .delete(s.traders)
      .where(eq(s.traders.id, traderId))
      .returning({ stripeCustomerId: s.traders.stripeCustomerId });
    return gone;
  });
}

/** End the trader's billing in Stripe (if any), delete their data, then their auth user. */
export async function deleteAllForTrader(
  db: Db,
  trader: { id: string; clerkUserId: string; stripeCustomerId?: string | null; stripeCheckoutSessionId?: string | null },
  users: AuthUserDirectory,
  billing: BillingCustomers,
): Promise<void> {
  if (trader.stripeCheckoutSessionId) await billing.closeCheckoutSession(trader.stripeCheckoutSessionId);
  if (trader.stripeCustomerId) await billing.deleteCustomer(trader.stripeCustomerId);
  const gone = await deleteTraderData(db, trader.id);
  // A webhook may have stored a customer after `trader` was read. Best effort:
  // the data is already gone, and a later event about it is ended as an orphan.
  if (gone?.stripeCustomerId && gone.stripeCustomerId !== trader.stripeCustomerId) {
    await billing.deleteCustomer(gone.stripeCustomerId).catch((e) => {
      console.error("delete-all: could not delete a late Stripe customer:", (e as Error).name);
    });
  }
  await users.deleteUser(trader.clerkUserId);
}
