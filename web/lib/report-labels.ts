/**
 * Fixed words for the report page: names for field ids and fixed sentences.
 * No number is formatted here. Confidence names and rule sentences come from
 * the engine (ResolvedReport confidence_label, rule_text); legacyRuleText is
 * only the fallback for a report stored before the engine wrote rule_text, and
 * prints a rule's own parameter exactly as the stored rule spec holds it.
 */
import type { RuleSpec } from "@/lib/report-types";

const LEAF_LABELS: Record<string, string> = {
  net: "Net P&L",
  gross: "Gross P&L",
  win_rate: "Win rate",
  avg_win: "Average win",
  avg_loss: "Average loss",
  median_win: "Median win",
  median_loss: "Median loss",
  avg_win_pts: "Average win (points per contract)",
  avg_loss_pts: "Average loss (points per contract)",
  median_win_pts: "Median win (points per contract)",
  median_loss_pts: "Median loss (points per contract)",
  rr_achieved: "Reward to risk achieved",
  expectancy: "Expectancy per trade",
  expectancy_per_contract: "Expectancy per contract",
  breakeven_wr: "Break-even win rate after costs",
  profit_factor: "Profit factor",
  costs: "Costs",
  cost_share_of_gross: "Costs as a share of gross",
  max_drawdown: "Max drawdown",
  longest_losing_streak: "Longest losing streak",
  trades_per_day: "Trades per day",
  n: "Trades",
  n_trades: "Closed trades",
  n_days: "Trading days",
  n_wins: "Wins",
  n_losses: "Losses",
  n_scratches: "Scratches",
  r_usd: "1R",
  risk_usd: "Risk per trade (1R)",
  stop_pts: "Stop (1R)",
  reward_r: "Target",
  target_usd: "Target in dollars",
  target_pts: "Target in points",
  target_breakeven_wr: "Break-even win rate at your target, before costs",
  avg_win_r: "Average win",
  avg_loss_r: "Average loss",
  expectancy_r: "Expectancy per trade",
  net_r: "Net result",
  worst_r: "Worst trade",
  n_at_target: "Wins that made your full target",
  n_over_risk: "Losses beyond your risk",
  n_stops_over_risk: "Stops placed wider than your risk",
  max_dd_eod: "Max drawdown (end of day)",
  max_dd_realized: "Max drawdown (realized)",
  est_intraday_trailing: "Intraday trailing drawdown (estimate, may understate)",
};

/** How 1R was set for the report's risk section (coach_engine.risk Basis). */
export const RISK_BASIS_TEXT: Record<string, string> = {
  usd: "1R is the dollar risk per trade you set, at any size.",
  points: "1R is the stop in points you set, the same on every market.",
  record: "You set a target but no risk, so 1R comes from your record: your stop orders, or your median loss.",
};

function humanize(token: string): string {
  const s = token.replace(/[_-]+/g, " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : token;
}

/** A name for a where-you-stand field id, e.g. "core.win_rate" -> "Win rate". */
export function statLabel(fieldId: string): string {
  const parts = fieldId.split(".");
  const leaf = parts[parts.length - 1];
  const name = LEAF_LABELS[leaf] ?? humanize(leaf);
  // Per-account fields carry the engine's alias (ACC1), never a real name.
  if (parts[0] === "acct" && parts.length > 2) return `${name} · ${parts[1]}`;
  return name;
}

/** A name for a next-100 target id, e.g. "target.win_rate" -> "Win rate". */
export function targetLabel(targetId: string): string {
  const leaf = targetId.replace(/^target\./, "");
  return LEAF_LABELS[leaf] ?? humanize(leaf);
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);
const hhmm = (t: string | undefined) => (t ?? "").slice(0, 5);

/**
 * The rule as a sentence, for a report stored without the engine's rule_text.
 * Parameters are printed as written in the spec.
 */
export function legacyRuleText(rule: RuleSpec): string {
  switch (rule.kind) {
    case "cap_per_day":
      if (rule.n !== undefined) return `At most ${rule.n} ${plural(rule.n, "trade", "trades")} a day`;
      break;
    case "daily_stop":
      if (rule.r_multiple !== undefined) return `Stop for the day once you are down ${String(rule.r_multiple)}R`;
      break;
    case "skip_window":
      if (rule.start && rule.end) return `No new trades from ${hhmm(rule.start)} to ${hhmm(rule.end)} ET`;
      break;
    case "no_size_up_after_loss":
      return "Don't size up after a loss";
    case "cooldown":
      if (rule.minutes !== undefined)
        return `After a losing trade, wait ${rule.minutes} ${plural(rule.minutes, "minute", "minutes")} before the next entry`;
      break;
    case "max_size":
      if (rule.n !== undefined) return `Trade at most ${rule.n} ${plural(rule.n, "contract", "contracts")}`;
      break;
    case "exit_at_plan":
      return "Exit only at your stop or your target";
  }
  return humanize(rule.kind);
}

/** The chip of a finding stored without the engine's confidence_label. */
export const NO_CONFIDENCE = "Confidence not available";
/** A next-100 target with no baseline (the new-trader starter goal). */
export const NO_BASELINE = "No baseline yet";

export const HELD_MESSAGE = "Your report needs a manual check; we'll email you.";
export const FAILED_MESSAGE = "We couldn't finish this report. Please try uploading again, or contact support.";
export const PENDING_MESSAGE = "Your report is being written. This page refreshes on its own.";
/** Shown when a stored report somehow lacks its footer (final wording: Task 27). */
export const FOOTER = "Not investment advice.";

/** Cycle review verdicts (coach_engine.cycle): whether a before-vs-after change is beyond noise. */
export const VERDICT_TEXT: Record<string, string> = {
  beyond_noise: "Beyond noise",
  suggestive: "Maybe real, not proven",
  within_noise: "Within noise",
  too_early: "Too early to tell",
};

const COMPARISON_TEXT: Record<string, string> = {
  expectancy: "Expectancy per trade",
  win_rate: "Win rate",
  trades_per_day: "Trades per day",
};

/** A name for a cycle comparison id ("cycle.cmp.win_rate" -> "Win rate"; rule_<i> -> "Kept: <rule>"). */
export function comparisonLabel(
  comparisonId: string,
  rules: { rule_ref: string; rule: RuleSpec; rule_text?: string | null }[],
): string {
  const key = comparisonId.replace(/^cycle\.cmp\./, "");
  const m = /^rule_([1-9][0-9]*)$/.exec(key);
  if (m) {
    const r = rules.find((x) => x.rule_ref === `track.rule.${m[1]}`);
    return r ? `Kept: ${r.rule_text ?? legacyRuleText(r.rule)}` : "Rule kept";
  }
  return COMPARISON_TEXT[key] ?? humanize(key);
}

/** Dashboard target status (coach_engine.tracking.Status). */
export const STATUS_TEXT: Record<string, string> = { on_track: "On track", behind: "Behind", too_early: "Too early to tell" };
