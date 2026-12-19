/**
 * A synthetic ready report with four playbook rules and two next-100 targets,
 * for the adopt (plan storage) tests. Made-up numbers; never real trader data.
 */
import { READY_REPORT } from "./report";

export const PLAN_REPORT = {
  ...READY_REPORT,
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
      based_on: ["find.2", "sim.skip_window.0930-0940"],
    },
    {
      rule: { kind: "cooldown", minutes: 15, id: "cooldown.15" },
      why: "Waiting after a loss would have added +$120.",
      based_on: ["sim.cooldown.15"],
      rule_text: "After a losing trade, wait 15 minutes before the next entry",
    },
    {
      rule: { kind: "no_size_up_after_loss", id: "no_size_up_after_loss" },
      why: "Not sizing up after a loss would have added +$80.",
      based_on: ["sim.no_size_up_after_loss"],
    },
  ],
};

/** The EngineResult registry: the targets' values the plan copies, plus confidence labels. */
export const PLAN_ENGINE_RESULT = {
  registry: {
    fields: {
      "core.net": { value: "-412.00", kind: "usd" },
      "find.1.confidence.label": { value: "strong", kind: "text" },
      "find.2.confidence.label": { value: "worth_testing", kind: "text" },
      "target.win_rate.metric_id": { value: "win_rate", kind: "text" },
      "target.win_rate.baseline": { value: "0.417", kind: "pct" },
      "target.win_rate.target": { value: "0.45", kind: "pct" },
      "target.trades_per_day.metric_id": { value: "trades_per_day", kind: "text" },
      "target.trades_per_day.baseline": { value: "3.40", kind: "num" },
      "target.trades_per_day.target": { value: "2.00", kind: "num" },
    },
  },
};
