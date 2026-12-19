/**
 * Synthetic report fixtures for vitest and Playwright. Made-up numbers in the
 * shape the worker stores (docs/worker-contract.md); never real trader data.
 */
export const READY_REPORT = {
  headline: "Your third trade of the day and later cost you $1,849; overall your net is −$412.",
  where_you_stand: [
    { field_id: "core.win_rate", display: "41.7%" },
    { field_id: "core.rr_achieved", display: "1.12:1" },
    { field_id: "core.breakeven_wr", display: "47.2%" },
    { field_id: "core.net", display: "−$412" },
  ],
  findings: [
    {
      finding_id: "find.1",
      title: "Trades after your second of the day lose money",
      evidence: "From the third trade on, your net is −$1,849 over 38 trades.",
      cost: { field_id: "find.1.impact", display: "$1,849" },
      confidence_from: "find.1.confidence",
      confidence: "strong",
      confidence_label: "Strong",
    },
    {
      finding_id: "find.2",
      title: "The first ten minutes after the open",
      evidence: "Entries from 09:30 to 09:40 net −$622.",
      cost: { field_id: "find.2.impact", display: "$622" },
      confidence_from: "find.2.confidence",
      confidence: "worth_testing",
      confidence_label: "Worth testing",
    },
  ],
  playbook: [
    {
      rule: { kind: "cap_per_day", n: 2, id: "cap_per_day.2" },
      why: "Capping at two trades a day would have added +$1,510 on your record.",
      based_on: ["find.1", "sim.cap_per_day.2"],
      rule_text: "At most 2 trades a day",
    },
    {
      rule: { kind: "skip_window", start: "09:30:00", end: "09:40:00", id: "skip_window.0930-0940" },
      why: "Skipping the first ten minutes would have added +$290.",
      based_on: ["find.2"],
      rule_text: "No new trades from 09:30 to 09:40 ET",
    },
  ],
  next_100: [
    { target_id: "target.win_rate", why: "Aim for 45.0% against 41.7% now.", baseline_display: "41.7%", target_display: "45.0%" },
    {
      target_id: "target.trades_per_day",
      why: "Aim for 2.00 against 3.40 now.",
      baseline_display: "3.40",
      target_display: "2.00",
    },
  ],
  not_sure_yet: [{ segment_id: "unsure.1", note: "Trading MNQ: need 24 more trades to tell." }],
  footer: "Not investment advice.",
};

/**
 * A ready report stored before the engine wrote display fields (no confidence,
 * confidence_label, rule_text, baseline_display, target_display): it must still render.
 */
function without<T extends object, K extends keyof T>(o: T, ...keys: K[]): Omit<T, K> {
  const copy = { ...o };
  for (const k of keys) delete copy[k];
  return copy;
}

export const LEGACY_REPORT = {
  ...READY_REPORT,
  findings: READY_REPORT.findings.map((f) => without(f, "confidence", "confidence_label")),
  playbook: READY_REPORT.playbook.map((r) => without(r, "rule_text")),
  next_100: READY_REPORT.next_100.map((t) => without(t, "baseline_display", "target_display")),
};

/**
 * Some EngineResult registry fields, stored beside the report. The page never
 * reads them: every label it shows is in the ResolvedReport.
 */
export const ENGINE_RESULT = {
  registry: {
    fields: {
      "core.net": { value: "-412.00", kind: "usd" },
      "find.1.confidence.label": { value: "strong", kind: "text" },
      "find.1.confidence.trades_needed": { value: 0, kind: "count" },
      "find.2.confidence.label": { value: "worth_testing", kind: "text" },
    },
  },
};

/** What the worker stores for a held report: outcome codes only. */
export const HELD_REPORT = {
  held: true,
  attempts: [
    { outcome: "rejected", codes: ["bare_digit"] },
    { outcome: "rejected", codes: ["unknown_ref"] },
  ],
};
