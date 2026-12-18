"use server";

import { revalidatePath } from "next/cache";
import { getDb } from "@/db";
import { requireTrader } from "@/lib/auth";
import { createShareLink, revokeShareLink } from "@/lib/share";

export type ShareState = { token?: string; error?: string; createdAt?: number };

/** Create a share link for the signed-in trader's own ready report. The token is returned once and never stored. */
export async function createShareLinkAction(reportId: string): Promise<ShareState> {
  const trader = await requireTrader();
  const created = await createShareLink(getDb(), trader.id, reportId);
  if (!created) return { error: "This report can't be shared." };
  revalidatePath(`/reports/${reportId}`);
  return { token: created.token, createdAt: Date.now() };
}

export async function revokeShareLinkAction(reportId: string, linkId: string): Promise<void> {
  const trader = await requireTrader();
  await revokeShareLink(getDb(), trader.id, linkId);
  revalidatePath(`/reports/${reportId}`);
}
