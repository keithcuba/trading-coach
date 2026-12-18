"use server";

import { redirect } from "next/navigation";

export async function signInAsTestUser(formData: FormData): Promise<void> {
  // Dynamic import: test-provider throws on load outside test mode.
  const { signInTestUser } = await import("@/lib/auth/test-provider");
  await signInTestUser(String(formData.get("userId") ?? ""));
  redirect("/settings/accounts");
}
