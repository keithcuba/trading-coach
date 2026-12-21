/**
 * Adopted plans (spec §9.5, plan Task 24). Adopting rules on a ready report
 * writes a plans row: the chosen playbook rules (engine RuleSpecs, exactly as
 * the report wrote them, in playbook order) and the report's next-100 targets
 * (metric id and target value, read from the report's EngineResult). The
 * cycle starts at the trader's first decision entered at or after adopted_at
 * (coach_engine.tracking).
 *
 * Re-adopting replaces the current plan with a new cycle, so it needs the
 * trader's confirmation: without `confirmReplaces` equal to the current cycle
 * number nothing is stored and the answer is "confirm". A confirmation for a
 * cycle that is no longer the current one asks again.
 *
 * The rules and targets are trader-derived, so they are sealed in plan_enc
 * (envelope v1, context "plans:<trader_id>"), like fills and reports.
 */
import { and, desc, eq, isNotNull, lt, max } from "drizzle-orm";
import { z } from "zod";
import type { Db } from "@/db";
import * as s from "@/db/schema";
import { decryptJson, encryptJson, type KeyWrapper } from "@/lib/crypto";
import { resolvedReportSchema, type RuleSpec } from "@/lib/report-types";
import { findOwnReport } from "@/lib/reports";

export type PlanTarget = { metric_id: string; target: string };
export type PlanBody = {
  rules: RuleSpec[];
  targets: PlanTarget[];
  /** The engine's sentence for each rule (the report's rule_text), same order; display only. */
  rule_texts?: (string | null)[];
  /** The trader's risk plan at adoption: the cycle keeps this 1R if the settings change later. */
  risk?: PlanRisk;
};
type PlanRisk = { risk_per_trade_usd: string | null; stated_stop_pts: string | null; reward_r: string | null };
/**
 * The current cycle's progress, as the worker stores it after each upload
 * (coach_engine.cycle.ProgressView in plans.progress_enc): display strings only.
 */
const progressSchema = z.object({
  n_so_far: z.string(),
  of: z.string(),
  cycle_complete: z.boolean(),
  rules: z.array(
    z.object({
      rule: resolvedReportSchema.shape.playbook.element.shape.rule,
      rule_text: z.string().nullish(),
      scope: z.string(),
      days_kept: z.string(),
      days_total: z.string(),
      decisions_kept: z.string(),
      decisions_total: z.string(),
      days_unmeasured: z.string(),
      net_kept: z.string(),
      net_broken: z.string(),
    }),
  ),
  targets: z.array(
    z.object({
      metric_id: z.string(),
      value: z.string(),
      target: z.string(),
      n_so_far: z.string(),
      of: z.string(),
      status: z.enum(["on_track", "behind", "too_early"]),
    }),
  ),
});
export type PlanProgress = z.infer<typeof progressSchema>;

export type StoredPlan = PlanBody & {
  id: string;
  cycleNo: number;
  adoptedAt: Date;
  sourceReportId: string | null;
  /** Null until the worker's first report job after adoption. */
  progress: PlanProgress | null;
  progressAt: Date | null;
  /** The cycle review report, once the cycle reached 100 decisions. */
  cycleReportId: string | null;
};

export type AdoptRequest = {
  reportId: string;
  /** RuleSpec ids from the report's playbook ("cap_per_day.2"). */
  ruleIds: string[];
  /** The current plan's cycle number, once the trader confirmed starting a new cycle. */
  confirmReplaces?: number;
};

export type AdoptResult =
  | { status: "adopted"; plan: StoredPlan }
  | { status: "confirm"; replaces: { cycleNo: number; adoptedAt: Date } }
  | { status: "error"; error: string };

const planContext = (traderId: string) => ({ table: "plans", traderId });

const planBodySchema = z.object({
  rules: z.array(resolvedReportSchema.shape.playbook.element.shape.rule),
  targets: z.array(z.object({ metric_id: z.string(), target: z.string() })),
  rule_texts: z.array(z.string().nullable()).optional(),
  risk: z
    .object({
      risk_per_trade_usd: z.string().nullable(),
      stated_stop_pts: z.string().nullable(),
      reward_r: z.string().nullable(),
    })
    .optional(),
});

type EngineFields = { registry?: { fields?: Record<string, { value?: unknown; kind?: string }> } };

/** The report's playbook and targets, if it is the trader's own ready report. */
async function adoptableReport(db: Db, wrapper: KeyWrapper, traderId: string, reportId: string) {
  const row = await findOwnReport(db, traderId, reportId);
  if (!row || row.status !== "ready" || !row.reportEnc) return null;
  const ctx = { table: "reports", traderId };
  const parsed = resolvedReportSchema.safeParse(await decryptJson(row.reportEnc, wrapper, ctx));
  if (!parsed.success) return null;
  const engine = row.engineResultEnc ? await decryptJson<EngineFields>(row.engineResultEnc, wrapper, ctx) : null;
  const fields = engine?.registry?.fields ?? {};
  const targets: PlanTarget[] = [];
  for (const t of parsed.data.next_100) {
    const metric = fields[`${t.target_id}.metric_id`]?.value;
    const value = fields[`${t.target_id}.target`]?.value;
    // A target the engine result can't back with a value is not tracked.
    if (typeof metric !== "string" || (typeof value !== "string" && typeof value !== "number")) continue;
    targets.push({ metric_id: metric, target: String(value) });
  }
  return { row, report: parsed.data, targets };
}

/** The ids of the rules the trader may adopt from this report (its playbook, in order); [] if none. */
export async function adoptableRuleIds(db: Db, wrapper: KeyWrapper, traderId: string, reportId: string): Promise<string[]> {
  const found = await adoptableReport(db, wrapper, traderId, reportId);
  return found ? found.report.playbook.flatMap((r) => (r.rule.id ? [r.rule.id] : [])) : [];
}

async function openPlan(row: s.PlanRow, wrapper: KeyWrapper): Promise<StoredPlan> {
  const ctx = planContext(row.traderId);
  const body = planBodySchema.parse(await decryptJson(row.planEnc, wrapper, ctx));
  const progress = row.progressEnc ? progressSchema.parse(await decryptJson(row.progressEnc, wrapper, ctx)) : null;
  return {
    id: row.id,
    cycleNo: row.cycleNo,
    adoptedAt: row.adoptedAt,
    sourceReportId: row.sourceReportId,
    ...body,
    progress,
    progressAt: row.progressAt,
    cycleReportId: row.cycleReportId,
  };
}

/** The trader's current plan (the highest cycle), or null if they never adopted one. */
export async function activePlan(db: Db, wrapper: KeyWrapper, traderId: string): Promise<StoredPlan | null> {
  const [row] = await db.select().from(s.plans).where(eq(s.plans.traderId, traderId)).orderBy(desc(s.plans.cycleNo)).limit(1);
  return row ? openPlan(row, wrapper) : null;
}

export async function adoptPlan(db: Db, wrapper: KeyWrapper, traderId: string, req: AdoptRequest): Promise<AdoptResult> {
  const wanted = new Set(req.ruleIds);
  if (wanted.size === 0) return { status: "error", error: "Choose at least one rule to adopt." };
  const found = await adoptableReport(db, wrapper, traderId, req.reportId);
  if (!found) return { status: "error", error: "Rules can only be adopted from your own finished report." };
  const picked = found.report.playbook.filter((r) => r.rule.id !== undefined && wanted.has(r.rule.id));
  if (picked.length !== wanted.size) return { status: "error", error: "That rule isn't in this report's playbook." };
  const [risk] = await db
    .select({
      risk_per_trade_usd: s.traders.riskPerTradeUsd,
      stated_stop_pts: s.traders.statedStopPts,
      reward_r: s.traders.rewardR,
    })
    .from(s.traders)
    .where(eq(s.traders.id, traderId));
  const body: PlanBody = {
    rules: picked.map((r) => r.rule),
    targets: found.targets,
    rule_texts: picked.map((r) => r.rule_text ?? null),
    risk,
  };
  const planEnc = await encryptJson(body, wrapper, planContext(traderId));

  return db.transaction(async (tx) => {
    // One adoption at a time per trader: the trader row is the lock.
    await tx.select({ id: s.traders.id }).from(s.traders).where(eq(s.traders.id, traderId)).for("update");
    const [current] = await tx
      .select({ cycleNo: s.plans.cycleNo, adoptedAt: s.plans.adoptedAt })
      .from(s.plans)
      .where(eq(s.plans.traderId, traderId))
      .orderBy(desc(s.plans.cycleNo))
      .limit(1);
    if (current && req.confirmReplaces !== current.cycleNo) {
      return { status: "confirm", replaces: { cycleNo: current.cycleNo, adoptedAt: current.adoptedAt } } as const;
    }
    const [{ top }] = await tx.select({ top: max(s.plans.cycleNo) }).from(s.plans).where(and(eq(s.plans.traderId, traderId)));
    const [row] = await tx
      .insert(s.plans)
      .values({ traderId, cycleNo: (top ?? 0) + 1, planEnc, sourceReportId: found.row.id })
      .returning();
    return {
      status: "adopted",
      plan: await openPlan(row, wrapper),
    } as const;
  });
}

/** Cycle reviews of the trader's earlier plans (cycles before `beforeCycle`), newest first. */
export async function pastCycleReviews(
  db: Db,
  traderId: string,
  beforeCycle: number,
): Promise<{ cycleNo: number; reportId: string }[]> {
  const rows = await db
    .select({ cycleNo: s.plans.cycleNo, reportId: s.plans.cycleReportId })
    .from(s.plans)
    .where(and(eq(s.plans.traderId, traderId), lt(s.plans.cycleNo, beforeCycle), isNotNull(s.plans.cycleReportId)))
    .orderBy(desc(s.plans.cycleNo));
  return rows.flatMap((r) => (r.reportId ? [{ cycleNo: r.cycleNo, reportId: r.reportId }] : []));
}
