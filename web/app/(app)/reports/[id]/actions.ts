"use server";

import { revalidatePath } from "next/cache";
import { getDb } from "@/db";
import { requireTrader } from "@/lib/auth";
import { keyWrapperFromEnv } from "@/lib/crypto";
import { adoptPlan } from "@/lib/plans";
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

export type AdoptState = {
  status?: "adopted" | "confirm" | "error";
  /** adopted: the new plan's cycle. */
  cycleNo?: number;
  /** confirm: the current plan the adoption would replace. */
  replaces?: { cycleNo: number; adoptedOn: string };
  error?: string;
};

/**
 * Adopt the ticked playbook rules as the trader's plan. Re-adopting while a plan
 * exists answers "confirm" and stores nothing until the trader confirms the new
 * cycle (the confirm button submits confirmReplaces = the current cycle number).
 */
export async function adoptRulesAction(reportId: string, _prev: AdoptState, form: FormData): Promise<AdoptState> {
  const trader = await requireTrader();
  const ruleIds = form.getAll("rule").filter((v): v is string => typeof v === "string");
  const confirm = form.get("confirmReplaces");
  const confirmReplaces = typeof confirm === "string" && /^[1-9][0-9]{0,6}$/.test(confirm) ? Number(confirm) : undefined;
  const out = await adoptPlan(getDb(), keyWrapperFromEnv(), trader.id, { reportId, ruleIds, confirmReplaces });
  switch (out.status) {
    case "error":
      return { status: "error", error: out.error };
    case "confirm":
      return {
        status: "confirm",
        replaces: { cycleNo: out.replaces.cycleNo, adoptedOn: out.replaces.adoptedAt.toISOString().slice(0, 10) },
      };
    case "adopted":
      revalidatePath(`/reports/${reportId}`);
      revalidatePath("/dashboard");
      return { status: "adopted", cycleNo: out.plan.cycleNo };
  }
}
