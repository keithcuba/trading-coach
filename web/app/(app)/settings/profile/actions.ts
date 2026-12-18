"use server";

import { eq } from "drizzle-orm";
import { revalidatePath } from "next/cache";
import { getDb } from "@/db";
import { traders } from "@/db/schema";
import { requireTrader } from "@/lib/auth";
import { parseProfileForm, type ProfileErrors } from "@/lib/profile";

/** On error, `values` echoes what was submitted so the form (which React resets after an action) keeps it. */
export type ProfileFormState = {
  errors?: ProfileErrors;
  values?: Record<string, string>;
  saved?: boolean;
  savedAt?: number;
};

const submitted = (fd: FormData) =>
  Object.fromEntries(["tz", "platform", "defaultCommissionPerSide"].map((k) => [k, String(fd.get(k) ?? "")]));

export async function updateProfile(_prev: ProfileFormState, formData: FormData): Promise<ProfileFormState> {
  const trader = await requireTrader();
  const parsed = parseProfileForm(formData);
  if (!parsed.ok) return { errors: parsed.errors, values: submitted(formData) };
  await getDb().update(traders).set(parsed.data).where(eq(traders.id, trader.id));
  revalidatePath("/settings", "layout");
  return { saved: true, savedAt: Date.now() };
}
