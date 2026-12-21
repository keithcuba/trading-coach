"use server";

import { eq } from "drizzle-orm";
import { revalidatePath } from "next/cache";
import { getDb } from "@/db";
import { traders } from "@/db/schema";
import { requireTrader } from "@/lib/auth";
import { parseRiskForm, type RiskErrors } from "@/lib/risk";

export type RiskFormState = { errors?: RiskErrors; savedAt?: number; cleared?: boolean };

export async function updateRisk(_prev: RiskFormState, formData: FormData): Promise<RiskFormState> {
  const trader = await requireTrader();
  const parsed = parseRiskForm(formData);
  if (!parsed.ok) return { errors: parsed.errors };
  await getDb().update(traders).set(parsed.data).where(eq(traders.id, trader.id));
  revalidatePath("/settings", "layout");
  revalidatePath("/upload");
  const { riskPerTradeUsd, statedStopPts } = parsed.data;
  return { savedAt: Date.now(), cleared: riskPerTradeUsd === null && statedStopPts === null };
}
