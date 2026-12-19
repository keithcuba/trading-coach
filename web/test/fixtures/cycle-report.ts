/**
 * A synthetic cycle review report (coach_engine ResolvedCycleReport shape) and a
 * stored progress view (coach_engine.cycle.ProgressView). Made-up numbers.
 */
import { READY_REPORT } from "./report";

export const CYCLE_REPORT = {
  ...READY_REPORT,
  cycle_review: {
    cycle_no: { field_id: "cycle.no", display: "1" },
    summary: "This cycle your net per trade moved from −$4.10 to +$6.25.",
    changes: [
      {
        comparison_id: "cycle.cmp.expectancy",
        note: "From −$4.10 to +$6.25 this cycle: a real change.",
        verdict: "beyond_noise",
        direction: "better",
        before: { field_id: "cycle.cmp.expectancy.before", display: "−$4.10" },
        after: { field_id: "cycle.cmp.expectancy.after", display: "+$6.25" },
      },
      {
        comparison_id: "cycle.cmp.rule_1",
        note: "You kept the cap more often, but it could be chance.",
        verdict: "within_noise",
        direction: "better",
        before: { field_id: "cycle.cmp.rule_1.before", display: "71.0%" },
        after: { field_id: "cycle.cmp.rule_1.after", display: "80.0%" },
      },
    ],
    rules: [
      {
        rule_ref: "track.rule.1",
        rule: { kind: "cap_per_day", n: 2, id: "cap_per_day.2" },
        rule_text: "Engine: no more than 2 trades a day",
        decision: "keep",
        why: "You kept it on 40 of 50 days, and kept days netted +$410.",
        days_kept: { field_id: "track.rule.1.days_kept", display: "40" },
        days_total: { field_id: "track.rule.1.days_total", display: "50" },
      },
    ],
  },
};

export const PROGRESS_VIEW = {
  n_so_far: "44",
  of: "100",
  cycle_complete: false,
  rules: [
    {
      rule: { kind: "cap_per_day", n: 2, id: "cap_per_day.2" },
      rule_text: "At most 2 trades a day",
      scope: "day",
      days_kept: "18",
      days_total: "21",
      decisions_kept: "41",
      decisions_total: "44",
      days_unmeasured: "0",
      net_kept: "+$530",
      net_broken: "−$412",
    },
  ],
  targets: [
    { metric_id: "win_rate", value: "31.8%", target: "45.0%", n_so_far: "44", of: "100", status: "behind" },
  ],
};
