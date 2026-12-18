"use server";

import { and, eq } from "drizzle-orm";
import { revalidatePath } from "next/cache";
import { getDb } from "@/db";
import { accounts } from "@/db/schema";
import { parseAccountForm, type FieldErrors } from "@/lib/accounts";
import { requireTrader } from "@/lib/auth";

export type AccountFormState = { errors?: FieldErrors; saved?: boolean; savedAt?: number };

const PATH = "/settings/accounts";

function isUniqueViolation(e: unknown): boolean {
  // pg error 23505; drizzle wraps driver errors in `cause`.
  const codes = [e, (e as { cause?: unknown })?.cause].map((x) => (x as { code?: string })?.code);
  return codes.includes("23505");
}

const duplicateName: AccountFormState = {
  errors: { externalName: "You already have an account with this name." },
};

export async function createAccount(_prev: AccountFormState, formData: FormData): Promise<AccountFormState> {
  const trader = await requireTrader();
  const parsed = parseAccountForm(formData);
  if (!parsed.ok) return { errors: parsed.errors };
  try {
    await getDb().insert(accounts).values({ ...parsed.data, traderId: trader.id });
  } catch (e) {
    if (isUniqueViolation(e)) return duplicateName;
    throw e;
  }
  revalidatePath(PATH);
  return { saved: true, savedAt: Date.now() };
}

export async function updateAccount(
  accountId: string,
  _prev: AccountFormState,
  formData: FormData,
): Promise<AccountFormState> {
  const trader = await requireTrader();
  const parsed = parseAccountForm(formData);
  if (!parsed.ok) return { errors: parsed.errors };
  let updated: { id: string }[];
  try {
    updated = await getDb()
      .update(accounts)
      .set(parsed.data)
      .where(and(eq(accounts.id, accountId), eq(accounts.traderId, trader.id)))
      .returning({ id: accounts.id });
  } catch (e) {
    if (isUniqueViolation(e)) return duplicateName;
    throw e;
  }
  if (updated.length === 0) return { errors: { form: "That account no longer exists." } };
  revalidatePath(PATH);
  return { saved: true, savedAt: Date.now() };
}

export async function deleteAccount(accountId: string): Promise<void> {
  const trader = await requireTrader();
  // Scoped to the signed-in trader: an id alone can't delete someone else's account.
  await getDb()
    .delete(accounts)
    .where(and(eq(accounts.id, accountId), eq(accounts.traderId, trader.id)));
  revalidatePath(PATH);
}
