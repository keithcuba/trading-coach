"use server";

import { redirect } from "next/navigation";
import { safeRedirectPath } from "@/lib/auth/redirect";

export async function signInAsTestUser(formData: FormData): Promise<void> {
  // Dynamic import: test-provider throws on load outside test mode.
  const { signInTestUser } = await import("@/lib/auth/test-provider");
  await signInTestUser(String(formData.get("userId") ?? ""));
  // Re-checked here: the hidden field is client input.
  redirect(safeRedirectPath(formData.get("redirectUrl")));
}
