import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Amounts } from "@/components/report/amounts";
import { ReportBody } from "@/components/report/report-body";
import { resolvedReportSchema } from "@/lib/report-types";
import { READY_REPORT } from "@/test/fixtures/report";
import { splitAmounts } from "@/lib/amounts";

const amounts = (s: string) => splitAmounts(s).filter((p) => p.amount).map((p) => p.text);

describe("splitAmounts", () => {
  it("finds each signed amount, sign and unit included", () => {
    expect(amounts("You netted \u2212$2,009 over 312 trades; best day +$290.")).toEqual(["\u2212$2,009", "+$290"]);
    expect(amounts("Average loss \u2212$32.83, win rate \u22123.5%, \u22121.00R, \u22123.50 pt, +2.31:1")).toEqual([
      "\u2212$32.83",
      "\u22123.5%",
      "\u22121.00R",
      "\u22123.50 pt",
      "+2.31:1",
    ]);
    expect(amounts("an en dash \u2013$5 and a hyphen -$7")).toEqual(["\u2013$5", "-$7"]);
  });

  it("leaves unsigned amounts, ranges and words alone, and keeps the text whole", () => {
    const s = "Max drawdown $1,862 over a 3-day run, 9:30-10:00";
    expect(amounts(s)).toEqual([]);
    for (const t of [s, "netted \u2212$2,009 in total", "+$1", ""]) {
      expect(splitAmounts(t).map((p) => p.text).join("")).toBe(t);
    }
  });
});

describe("Amounts", () => {
  it("wraps every signed amount in a no-wrap span, so a sign never ends a line alone", () => {
    const html = renderToStaticMarkup(createElement(Amounts, { text: "netted \u2212$2,009, then +$290" }));
    expect(html).toBe('netted <span class="amount">\u2212$2,009</span>, then <span class="amount">+$290</span>');
  });
});

describe("ReportBody", () => {
  it("keeps signed amounts together in the stats, prose and why lines, and leaves the text unchanged", () => {
    const html = renderToStaticMarkup(
      createElement(ReportBody, {
        view: { status: "ready", report: resolvedReportSchema.parse(READY_REPORT) },
        mode: "shared",
        reportId: "00000000-0000-4000-8000-000000000000",
      }),
    );
    expect(html).toContain('<dd><span class="amount">\u2212$412</span></dd>');
    expect(html).toContain('your net is <span class="amount">\u2212$1,849</span> over 38 trades');
    expect(html).toContain('added <span class="amount">+$1,510</span>');
    // An unsigned cost has no sign to lose.
    expect(html).toContain("<strong>$1,849</strong>");
    expect(html.replace(/<[^>]+>/g, "")).toContain(READY_REPORT.headline);
  });
});
