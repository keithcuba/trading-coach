/**
 * The trader's risk plan (coach_engine.risk): how much a trade risks, set in dollars
 * per trade or in points, and the target as a multiple of that risk (R).
 *
 * Exactly one of riskPerTradeUsd and statedStopPts is stored: the form asks which way
 * the trader sets their risk, and saving one clears the other.
 */
import { z } from "zod";
import { blankToNull, cleanMoney } from "./accounts";
import { CONTRACT_SPECS } from "./contract-specs";

export const RISK_BASES = ["usd", "points"] as const;
export type RiskBasis = (typeof RISK_BASES)[number];

const DOLLARS_RE = /^(?=\.?\d)\d{0,7}(\.\d{1,2})?$/;
const POINTS_RE = /^(?=\.?\d)\d{0,5}(\.\d{1,2})?$/;
const REWARD_RE = /^\d{1,2}(\.\d{1,2})?$/;

/** "3R" -> "3" */
const cleanReward = (v: unknown) => (typeof v === "string" ? v.trim().replace(/\s*r$/i, "") : v);

/** Below this the engine's 0.1R of slippage room would count nearly any win as a target reached. */
const MIN_REWARD = 0.5;

const positive = (re: RegExp, message: string, min = 0) =>
  z
    .string({ error: message })
    .regex(re, message)
    .refine((s) => Number(s) > 0 && Number(s) >= min, message);

const REWARD_MESSAGE = "Enter your target as a multiple of your risk, 0.5 or more, e.g. 2 for 2R.";

const riskInput = z.object({
  basis: z.enum(RISK_BASES, { error: "Choose dollars per trade or points." }),
  riskPerTradeUsd: z.preprocess(
    (v) => blankToNull(cleanMoney(v)),
    positive(DOLLARS_RE, "Enter your risk per trade in dollars, more than 0 (e.g. 200).").nullable(),
  ),
  statedStopPts: z.preprocess(
    (v) => blankToNull(cleanMoney(v)),
    positive(POINTS_RE, "Enter your stop in points, more than 0 (e.g. 4).").nullable(),
  ),
  rewardR: z.preprocess((v) => blankToNull(cleanReward(v)), positive(REWARD_RE, REWARD_MESSAGE, MIN_REWARD).nullable()),
});

export type RiskPlan = { riskPerTradeUsd: string | null; statedStopPts: string | null; rewardR: string | null };
export type RiskErrors = Partial<Record<"basis" | "riskPerTradeUsd" | "statedStopPts" | "rewardR" | "form", string>>;
export const RISK_FIELDS = ["basis", "riskPerTradeUsd", "statedStopPts", "rewardR"] as const;

export function parseRiskForm(formData: FormData): { ok: true; data: RiskPlan } | { ok: false; errors: RiskErrors } {
  const raw = Object.fromEntries(RISK_FIELDS.map((k) => [k, formData.get(k) ?? ""]));
  // The field for the other basis is ignored, whatever it holds.
  raw[raw.basis === "points" ? "riskPerTradeUsd" : "statedStopPts"] = "";
  const result = riskInput.safeParse(raw);
  if (result.success) {
    const { basis, riskPerTradeUsd, statedStopPts, rewardR } = result.data;
    // A target needs a risk to be a multiple of. Leaving both blank clears the plan.
    if (rewardR !== null && riskPerTradeUsd === null && statedStopPts === null) {
      return {
        ok: false,
        errors:
          basis === "usd"
            ? { riskPerTradeUsd: "Enter your risk per trade in dollars, or clear the target too." }
            : { statedStopPts: "Enter your stop in points, or clear the target too." },
      };
    }
    return { ok: true, data: { riskPerTradeUsd, statedStopPts, rewardR } };
  }
  const errors: RiskErrors = {};
  for (const issue of result.error.issues) {
    const key = issue.path[0] as keyof RiskErrors;
    errors[key] ??= issue.message;
  }
  return { ok: false, errors };
}

/** A stored numeric for an input: "200.00" -> "200", "2.50" -> "2.5". */
export const trimNumeric = (s: string | null) => (s === null ? "" : s.includes(".") ? s.replace(/\.?0+$/, "") : s);

export type PreviewRow = { contracts: number; stopPts: string; riskUsd: string; targetPts: string | null; targetUsd: string | null };

const hundredths = (s: string) => Math.round(Number(s) * 100);
const usd = (cents: number) =>
  `$${(cents / 100).toLocaleString("en-US", { minimumFractionDigits: cents % 100 ? 2 : 0, maximumFractionDigits: 2 })}`;
const pts = (x: number) => String(Number(x.toFixed(2)));

/**
 * What the plan means at each size, as the engine reads it: with a dollar risk the stop
 * is rounded down to a tick (never more than the risk) and the target up to one.
 * Null while the amount isn't valid.
 */
export function previewRows(
  form: { basis: RiskBasis; amount: string; rewardR: string },
  root: string,
  sizes: readonly number[] = [1, 2, 3, 4, 5],
): PreviewRow[] | null {
  const spec = CONTRACT_SPECS[root];
  const amount = String(cleanMoney(form.amount));
  const reward = String(cleanReward(form.rewardR));
  if (!spec || !(form.basis === "usd" ? DOLLARS_RE : POINTS_RE).test(amount) || Number(amount) <= 0) return null;
  const r = REWARD_RE.test(reward) && Number(reward) >= MIN_REWARD ? hundredths(reward) : null; // hundredths of R
  const value = hundredths(amount);
  return sizes.map((contracts) => {
    const tick = spec.tickValue * contracts; // cents a tick on the whole position
    if (form.basis === "usd") {
      const stopTicks = Math.floor(value / tick);
      const targetTicks = r === null ? null : Math.ceil((value * r) / (tick * 100));
      return {
        contracts,
        stopPts: pts((stopTicks * spec.tickSize) / 100),
        riskUsd: usd(stopTicks * tick),
        targetPts: targetTicks === null ? null : pts((targetTicks * spec.tickSize) / 100),
        targetUsd: targetTicks === null ? null : usd(targetTicks * tick),
      };
    }
    const risk = Math.round((value * tick) / spec.tickSize);
    return {
      contracts,
      stopPts: pts(value / 100),
      riskUsd: usd(risk),
      targetPts: r === null ? null : pts((value * r) / 10_000),
      targetUsd: r === null ? null : usd(Math.round((risk * r) / 100)),
    };
  });
}
