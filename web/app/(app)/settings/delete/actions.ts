"use server";

import { redirect } from "next/navigation";
import { getDb } from "@/db";
import { authMode, requireTrader } from "@/lib/auth";
import { authUserDirectory } from "@/lib/auth/users";
import { BillingNotConfiguredError, billingCustomers } from "@/lib/billing/customers";
import { deleteAllForTrader } from "@/lib/delete-all";
import { CONFIRM_WORD } from "./confirm";

const NOT_CONFIGURED = "Billing is not configured on this server; contact support.";

export type DeleteState = { error?: string };

/** Delete every row of the signed-in trader's data and their auth user, after the typed confirmation. */
export async function deleteAllAction(_prev: DeleteState, formData: FormData): Promise<DeleteState> {
  const trader = await requireTrader();
  if (String(formData.get("confirm") ?? "").trim() !== CONFIRM_WORD) {
    return { error: `Type ${CONFIRM_WORD} to confirm.` };
  }
  try {
    await deleteAllForTrader(getDb(), trader, authUserDirectory(), await billingCustomers());
  } catch (e) {
    if (e instanceof BillingNotConfiguredError) {
      // Retrying can't help: the deployment has no Stripe key but the trader has Stripe state.
      console.error("delete-all refused: the trader has Stripe state but Stripe is not configured");
      return { error: NOT_CONFIGURED };
    }
    console.error("delete-all failed:", (e as Error).name);
    return { error: "Something went wrong and not everything could be deleted. Please try again." };
  }
  if (authMode() === "test") {
    const { signOutTestUser } = await import("@/lib/auth/test-provider");
    await signOutTestUser();
  }
  // Clerk revokes the deleted user's sessions itself.
  redirect("/deleted");
}
