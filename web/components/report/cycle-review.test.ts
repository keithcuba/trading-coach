import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ReportBody } from "@/components/report/report-body";
import { resolvedReportSchema } from "@/lib/report-types";
import { CYCLE_REPORT } from "@/test/fixtures/cycle-report";
import { READY_REPORT } from "@/test/fixtures/report";

const render = (report: unknown) =>
  renderToStaticMarkup(
    createElement(ReportBody, {
      view: { status: "ready", report: resolvedReportSchema.parse(report) },
      mode: "shared",
      reportId: "00000000-0000-4000-8000-000000000000",
    }),
  );

describe("cycle review section", () => {
  it("renders after the headline: the engine's verdict and display strings beside each note", () => {
    const out = render(CYCLE_REPORT);
    expect(out.indexOf('data-section="headline"')).toBeLessThan(out.indexOf('data-section="cycle-review"'));
    expect(out.indexOf('data-section="cycle-review"')).toBeLessThan(out.indexOf('data-section="where-you-stand"'));
    expect(out).toContain("Cycle 1 review");
    // Signed amounts sit in no-wrap spans (components/report/amounts.tsx); the text is unchanged.
    expect(out.replace(/<[^>]+>/g, "")).toContain(CYCLE_REPORT.cycle_review.summary);
    expect(out).toContain("Expectancy per trade");
    // Rule names are the engine's rule_text, not formatted here.
    expect(out).toContain("Kept: Engine: no more than 2 trades a day");
    expect(out).toContain("Beyond noise");
    expect(out).toContain("Within noise");
    for (const s of ["−$4.10", "+$6.25", "71.0%", "80.0%"]) expect(out).toContain(s);
    expect(out).toContain("Keep: Engine: no more than 2 trades a day");
  });

  it("a cycle review stored without rule_text falls back to the legacy sentence", () => {
    const rules = CYCLE_REPORT.cycle_review.rules.map((r) => ({ ...r, rule_text: undefined }));
    const out = render({ ...CYCLE_REPORT, cycle_review: { ...CYCLE_REPORT.cycle_review, rules } });
    expect(out).toContain("Keep: At most 2 trades a day");
  });

  it("an initial report has no cycle section, and a malformed cycle_review is refused", () => {
    expect(render(READY_REPORT)).not.toContain("cycle-review");
    const bad = { ...CYCLE_REPORT, cycle_review: { ...CYCLE_REPORT.cycle_review, changes: [{ verdict: "real" }] } };
    expect(resolvedReportSchema.safeParse(bad).success).toBe(false);
  });
});
