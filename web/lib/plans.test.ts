import { eq } from "drizzle-orm";
import { afterAll, beforeAll, describe, expect, inject, it } from "vitest";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import { LocalKeyWrapper, decryptJson, encryptJson } from "@/lib/crypto";
import { activePlan, adoptPlan, adoptableRuleIds, pastCycleReviews } from "@/lib/plans";
import { PROGRESS_VIEW } from "@/test/fixtures/cycle-report";
import { PLAN_ENGINE_RESULT, PLAN_REPORT } from "@/test/fixtures/plan-report";
import { seedReport } from "@/test/seed";

let db: Db;
let close: () => Promise<void>;
const wrapper = new LocalKeyWrapper(Buffer.alloc(32, 0x5a));

beforeAll(() => {
  ({ db, close } = createDb(inject("databaseUrl")));
});
afterAll(async () => {
  await close();
});

async function seedPlanReport(traderId?: string) {
  const id = traderId ?? (await db.insert(s.traders).values({ clerkUserId: `user_plan_${crypto.randomUUID()}` }).returning())[0].id;
  const ctx = { table: "reports", traderId: id };
  const [report] = await db
    .insert(s.reports)
    .values({
      traderId: id,
      kind: "initial",
      status: "ready",
      reportEnc: await encryptJson(PLAN_REPORT, wrapper, ctx),
      engineResultEnc: await encryptJson(PLAN_ENGINE_RESULT, wrapper, ctx),
    })
    .returning();
  return { traderId: id, report };
}

const planRows = (traderId: string) => db.select().from(s.plans).where(eq(s.plans.traderId, traderId)).orderBy(s.plans.cycleNo);

describe("adoptPlan", () => {
  it("adopting 2 of 4 rules stores exactly those 2, with the report's targets, encrypted", async () => {
    const { traderId, report } = await seedPlanReport();
    expect(await adoptableRuleIds(db, wrapper, traderId, report.id)).toEqual([
      "cap_per_day.2",
      "skip_window.0930-0940",
      "cooldown.15",
      "no_size_up_after_loss",
    ]);
    const out = await adoptPlan(db, wrapper, traderId, {
      reportId: report.id,
      ruleIds: ["cooldown.15", "cap_per_day.2"],
    });
    expect(out.status).toBe("adopted");
    const rows = await planRows(traderId);
    expect(rows).toHaveLength(1);
    const [row] = rows;
    expect(row.cycleNo).toBe(1);
    expect(row.sourceReportId).toBe(report.id);
    expect(row.adoptedAt).toBeInstanceOf(Date);
    // Nothing trader-derived in plaintext: the rules and targets live in the envelope only.
    expect(row.planEnc.toString("latin1")).not.toContain("cap_per_day");
    const body = await decryptJson<{ rules: unknown[]; targets: unknown[] }>(row.planEnc, wrapper, { table: "plans", traderId });
    // In playbook order, exactly as the engine wrote each spec.
    expect(body.rules).toEqual([
      { kind: "cap_per_day", n: 2, id: "cap_per_day.2" },
      { kind: "cooldown", minutes: 15, id: "cooldown.15" },
    ]);
    expect(body.targets).toEqual([
      { metric_id: "win_rate", target: "0.45" },
      { metric_id: "trades_per_day", target: "2.00" },
    ]);
    // The engine's sentence for each adopted rule, for the dashboard (display only).
    expect((body as { rule_texts?: unknown }).rule_texts).toEqual([
      "At most 2 trades a day",
      "After a losing trade, wait 15 minutes before the next entry",
    ]);
    const active = await activePlan(db, wrapper, traderId);
    expect(active?.rules.map((r) => r.id)).toEqual(["cap_per_day.2", "cooldown.15"]);
    expect(active?.cycleNo).toBe(1);
  });

  it("keeps the risk plan the trader had when they adopted", async () => {
    const { traderId, report } = await seedPlanReport();
    await db.update(s.traders).set({ riskPerTradeUsd: "200", rewardR: "2" }).where(eq(s.traders.id, traderId));
    await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["cap_per_day.2"] });
    await db.update(s.traders).set({ riskPerTradeUsd: "400" }).where(eq(s.traders.id, traderId));
    expect((await activePlan(db, wrapper, traderId))?.risk).toEqual({
      risk_per_trade_usd: "200.00",
      stated_stop_pts: null,
      reward_r: "2.00",
    });
  });

  it("a re-adopt starts a new cycle only after confirmation", async () => {
    const { traderId, report } = await seedPlanReport();
    await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["cap_per_day.2"] });
    const [first] = await planRows(traderId);

    // Without confirmation: nothing is stored, and the answer names the cycle it would replace.
    const ask = await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["skip_window.0930-0940"] });
    expect(ask).toEqual({ status: "confirm", replaces: { cycleNo: 1, adoptedAt: first.adoptedAt } });
    expect(await planRows(traderId)).toHaveLength(1);
    expect((await activePlan(db, wrapper, traderId))?.rules.map((r) => r.id)).toEqual(["cap_per_day.2"]);

    // A confirmation for a cycle that is no longer the current one asks again.
    const stale = await adoptPlan(db, wrapper, traderId, {
      reportId: report.id,
      ruleIds: ["skip_window.0930-0940"],
      confirmReplaces: 7,
    });
    expect(stale.status).toBe("confirm");
    expect(await planRows(traderId)).toHaveLength(1);

    // Confirmed: cycle 2 starts now, and the first plan is kept as history.
    const done = await adoptPlan(db, wrapper, traderId, {
      reportId: report.id,
      ruleIds: ["skip_window.0930-0940"],
      confirmReplaces: 1,
    });
    expect(done.status).toBe("adopted");
    const rows = await planRows(traderId);
    expect(rows.map((r) => r.cycleNo)).toEqual([1, 2]);
    expect(rows[1].adoptedAt.getTime()).toBeGreaterThanOrEqual(rows[0].adoptedAt.getTime());
    const active = await activePlan(db, wrapper, traderId);
    expect(active?.cycleNo).toBe(2);
    expect(active?.rules.map((r) => r.id)).toEqual(["skip_window.0930-0940"]);
  });

  it("refuses an empty selection, a rule not in the report, another trader's report and a report that isn't ready", async () => {
    const { traderId, report } = await seedPlanReport();
    expect(await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: [] })).toMatchObject({ status: "error" });
    expect(
      await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["cap_per_day.2", "max_size.1"] }),
    ).toMatchObject({ status: "error" });
    const other = await seedPlanReport();
    expect(await adoptPlan(db, wrapper, other.traderId, { reportId: report.id, ruleIds: ["cap_per_day.2"] })).toMatchObject({
      status: "error",
    });
    const pending = await seedReport(db, wrapper, traderId, "pending");
    expect(await adoptPlan(db, wrapper, traderId, { reportId: pending.id, ruleIds: ["cap_per_day.2"] })).toMatchObject({
      status: "error",
    });
    expect(await planRows(traderId)).toHaveLength(0);
    expect(await planRows(other.traderId)).toHaveLength(0);
    expect(await activePlan(db, wrapper, traderId)).toBeNull();
  });

  it("a plan envelope moved to another trader does not open", async () => {
    const a = await seedPlanReport();
    const b = await seedPlanReport();
    await adoptPlan(db, wrapper, a.traderId, { reportId: a.report.id, ruleIds: ["cap_per_day.2"] });
    await adoptPlan(db, wrapper, b.traderId, { reportId: b.report.id, ruleIds: ["cooldown.15"] });
    const [rowA] = await planRows(a.traderId);
    await db.update(s.plans).set({ planEnc: rowA.planEnc }).where(eq(s.plans.traderId, b.traderId));
    await expect(activePlan(db, wrapper, b.traderId)).rejects.toThrow();
  });
});

describe("plan progress", () => {
  it("activePlan opens the worker's progress view and links the cycle review", async () => {
    const { traderId, report } = await seedPlanReport();
    await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["cap_per_day.2"] });
    expect((await activePlan(db, wrapper, traderId))?.progress).toBeNull();
    const [cycle] = await db.insert(s.reports).values({ traderId, kind: "cycle" }).returning();
    await db
      .update(s.plans)
      .set({
        progressEnc: await encryptJson(PROGRESS_VIEW, wrapper, { table: "plans", traderId }),
        progressAt: new Date(),
        cycleReportId: cycle.id,
      })
      .where(eq(s.plans.traderId, traderId));
    const plan = await activePlan(db, wrapper, traderId);
    expect(plan?.progress).toEqual(PROGRESS_VIEW);
    expect(plan?.cycleReportId).toBe(cycle.id);
    // A progress envelope sealed for the reports table does not open as a plan's.
    await db
      .update(s.plans)
      .set({ progressEnc: await encryptJson(PROGRESS_VIEW, wrapper, { table: "reports", traderId }) })
      .where(eq(s.plans.traderId, traderId));
    await expect(activePlan(db, wrapper, traderId)).rejects.toThrow();
  });

  it("earlier cycles' reviews stay listed after a re-adopt", async () => {
    const { traderId, report } = await seedPlanReport();
    await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["cap_per_day.2"] });
    const [cycle] = await db.insert(s.reports).values({ traderId, kind: "cycle" }).returning();
    await db.update(s.plans).set({ cycleReportId: cycle.id }).where(eq(s.plans.traderId, traderId));
    expect(await pastCycleReviews(db, traderId, 1)).toEqual([]);
    await adoptPlan(db, wrapper, traderId, { reportId: report.id, ruleIds: ["cooldown.15"], confirmReplaces: 1 });
    const current = await activePlan(db, wrapper, traderId);
    expect(current?.cycleNo).toBe(2);
    expect(current?.cycleReportId).toBeNull();
    expect(await pastCycleReviews(db, traderId, 2)).toEqual([{ cycleNo: 1, reportId: cycle.id }]);
    // another trader sees none of them
    const other = await seedPlanReport();
    expect(await pastCycleReviews(db, other.traderId, 9)).toEqual([]);
  });
});
