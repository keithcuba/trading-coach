import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { eq } from "drizzle-orm";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { inject } from "vitest";
import { ReportBody } from "@/components/report/report-body";
import { createDb, type Db } from "@/db";
import * as s from "@/db/schema";
import { LocalKeyWrapper, encryptJson } from "@/lib/crypto";
import { FAILED_MESSAGE, HELD_MESSAGE, ruleText, statLabel, targetLabel } from "@/lib/report-labels";
import type { ReportView } from "@/lib/report-types";
import { findOwnReport, reportView } from "@/lib/reports";
import { READY_REPORT } from "@/test/fixtures/report";
import { seedReport, seedTraderEverywhere } from "@/test/seed";

let db: Db;
let close: () => Promise<void>;
const wrapper = new LocalKeyWrapper(Buffer.alloc(32, 0x5a));

beforeAll(() => {
  ({ db, close } = createDb(inject("databaseUrl")));
});
afterAll(async () => {
  await close();
});

const html = (view: ReportView, mode: "owner" | "shared" = "owner") =>
  renderToStaticMarkup(createElement(ReportBody, { view, mode, reportId: "00000000-0000-4000-8000-000000000000" }));
// Visible text: tags dropped, entities decoded (an entity like &#x27; is not a digit the trader sees).
const text = (markup: string) =>
  markup
    .replace(/<[^>]*>/g, " ")
    .replace(/&#x([0-9a-f]+);/gi, (_, h: string) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#([0-9]+);/g, (_, d: string) => String.fromCodePoint(Number(d)))
    .replace(/&quot;/g, '"')
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");

describe("authorization", () => {
  it("finds a trader's own report and treats another trader's as not found", async () => {
    const a = await seedTraderEverywhere(db, wrapper);
    const b = await seedTraderEverywhere(db, wrapper);
    expect((await findOwnReport(db, a.trader.id, a.ready.id))?.id).toBe(a.ready.id);
    expect(await findOwnReport(db, b.trader.id, a.ready.id)).toBeNull();
    expect(await findOwnReport(db, a.trader.id, crypto.randomUUID())).toBeNull();
    expect(await findOwnReport(db, a.trader.id, "not-a-uuid")).toBeNull();
    expect(await findOwnReport(db, a.trader.id, "1' OR '1'='1")).toBeNull();
  });
});

describe("reportView", () => {
  it("opens a ready report with the row's context and reads confidence labels from the engine result", async () => {
    const { trader, ready } = await seedTraderEverywhere(db, wrapper);
    const view = await reportView(ready, wrapper);
    expect(view.status).toBe("ready");
    if (view.status !== "ready") return;
    expect(view.report.headline).toBe(READY_REPORT.headline);
    expect(view.confidence).toEqual({ "find.1": "strong", "find.2": "worth_testing" });
    // An envelope sealed for another trader does not open: it becomes "failed", never another's data.
    const other = await seedTraderEverywhere(db, wrapper);
    const moved = { ...ready, traderId: other.trader.id };
    expect(await reportView(moved, wrapper)).toEqual({ status: "failed" });
    expect(trader.id).not.toBe(other.trader.id);
  });

  it("never decrypts a held report", async () => {
    const { trader } = await seedTraderEverywhere(db, wrapper);
    const held = await seedReport(db, wrapper, trader.id, "held");
    // Even if report_enc held a full report, a held view carries nothing from it.
    const [tampered] = await db
      .update(s.reports)
      .set({ reportEnc: await encryptJson(READY_REPORT, wrapper, { table: "reports", traderId: trader.id }) })
      .where(eq(s.reports.id, held.id))
      .returning();
    expect(await reportView(tampered, wrapper)).toEqual({ status: "held" });
  });

  it("maps pending and failed, and a malformed ready body, to fixed states", async () => {
    const { trader } = await seedTraderEverywhere(db, wrapper);
    expect(await reportView(await seedReport(db, wrapper, trader.id, "pending"), wrapper)).toEqual({ status: "pending" });
    expect(await reportView(await seedReport(db, wrapper, trader.id, "failed"), wrapper)).toEqual({ status: "failed" });
    const [bad] = await db
      .insert(s.reports)
      .values({
        traderId: trader.id,
        kind: "initial",
        status: "ready",
        reportEnc: await encryptJson({ headline: 42 }, wrapper, { table: "reports", traderId: trader.id }),
      })
      .returning();
    expect(await reportView(bad, wrapper)).toEqual({ status: "failed" });
  });
});

describe("ReportBody", () => {
  it("held renders the manual-check sentence and no digits", () => {
    const out = html({ status: "held" });
    expect(text(out)).toContain(HELD_MESSAGE);
    expect(text(out)).not.toMatch(/[0-9]/);
  });

  it("failed renders a generic message with no digits", () => {
    const out = html({ status: "failed" });
    expect(text(out)).toContain("couldn");
    expect(FAILED_MESSAGE).not.toMatch(/[0-9]/);
    expect(text(out)).not.toMatch(/[0-9]/);
  });

  it("renders a ready report in the spec §8.4 order, ending with the footer", () => {
    const out = html({ status: "ready", report: READY_REPORT, confidence: { "find.1": "strong", "find.2": "worth_testing" } });
    const order = ["headline", "where-you-stand", "findings", "playbook", "next-100", "not-sure-yet", "footer"].map((id) =>
      out.indexOf(`data-section="${id}"`),
    );
    expect(order.every((i) => i >= 0)).toBe(true);
    expect([...order].sort((x, y) => x - y)).toEqual(order);
    expect(text(out).trim().endsWith("Not investment advice.")).toBe(true);
    for (const s of READY_REPORT.where_you_stand) expect(out).toContain(s.display);
    expect(out).toContain("Strong");
    expect(out).toContain("Worth testing");
    expect(out).toContain('type="checkbox"');
  });

  it("the shared mode has no adopt checkboxes", () => {
    const out = html({ status: "ready", report: READY_REPORT, confidence: {} }, "shared");
    expect(out).not.toContain('type="checkbox"');
    expect(out).toContain("At most 2 trades a day");
  });
});

describe("labels", () => {
  it("names stats, targets and rules without formatting numbers", () => {
    expect(statLabel("core.win_rate")).toBe("Win rate");
    expect(statLabel("acct.ACC1.max_dd_eod")).toBe("Max drawdown (end of day) · ACC1");
    expect(statLabel("core.some_new_thing")).toBe("Some new thing");
    expect(targetLabel("target.trades_per_day")).toBe("Trades per day");
    expect(ruleText({ kind: "cap_per_day", n: 1 })).toBe("At most 1 trade a day");
    expect(ruleText({ kind: "daily_stop", r_multiple: "1.5" })).toBe("Stop for the day once you are down 1.5R");
    expect(ruleText({ kind: "skip_window", start: "09:30:00", end: "09:40:00" })).toBe("No new trades from 09:30 to 09:40 ET");
    expect(ruleText({ kind: "cooldown", minutes: 10 })).toContain("10 minutes");
    expect(ruleText({ kind: "max_size", n: 2 })).toBe("Trade at most 2 contracts");
    expect(ruleText({ kind: "no_size_up_after_loss" })).toBe("Don't size up after a loss");
  });
});
