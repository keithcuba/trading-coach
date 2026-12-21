/**
 * The report the worker stores in reports.report_enc (docs/worker-contract.md):
 * coach_engine.coach.resolve.ResolvedReport for a ready report, outcome codes
 * only for a held one. Every number the trader sees is already a display
 * string here; the web never formats a number (spec §9.3, §9.4), and never
 * opens the EngineResult for display.
 *
 * The display fields (confidence, confidence_label, rule_text,
 * baseline_display, target_display) are optional: reports stored before the
 * engine wrote them lack them, and the page falls back.
 */
import { z } from "zod";

const stat = z.object({ field_id: z.string(), display: z.string() });

// A RuleSpec as pydantic dumps it (mode="json"): Decimals and times are strings.
const rule = z
  .object({
    kind: z.string(),
    id: z.string().optional(),
    n: z.number().int().optional(),
    minutes: z.number().int().optional(),
    r_multiple: z.union([z.string(), z.number()]).optional(),
    start: z.string().optional(),
    end: z.string().optional(),
  })
  .loose();

export const CONFIDENCE_LABELS = ["strong", "worth_testing", "too_early", "none"] as const;

// A cycle review's extra section (coach_engine.coach.resolve.ResolvedCycleReview):
// the coach's notes plus the engine's verdicts and display strings.
export const cycleReviewSchema = z.object({
  cycle_no: stat,
  summary: z.string(),
  changes: z.array(
    z.object({
      comparison_id: z.string(),
      note: z.string(),
      verdict: z.enum(["beyond_noise", "suggestive", "within_noise", "too_early"]),
      direction: z.enum(["better", "worse", "same"]),
      before: stat.nullable(),
      after: stat.nullable(),
    }),
  ),
  rules: z.array(
    z.object({
      rule_ref: z.string(),
      rule,
      rule_text: z.string().nullish(),
      decision: z.enum(["keep", "drop"]),
      why: z.string(),
      days_kept: stat,
      days_total: stat,
    }),
  ),
});

// The trader's own risk plan against their record (coach_engine.coach.resolve.ResolvedRisk).
export const riskReviewSchema = z.object({
  basis: z.string(),
  tolerance: z.string(),
  plan: z.array(stat),
  results: z.array(stat),
  sizes: z.array(
    z.object({
      root: z.string(),
      contracts: z.string(),
      stop: z.string(),
      risk: z.string(),
      target: z.string().nullish(),
      n: z.string(),
    }),
  ),
});

export const resolvedReportSchema = z.object({
  headline: z.string(),
  where_you_stand: z.array(stat),
  findings: z.array(
    z.object({
      finding_id: z.string(),
      title: z.string(),
      evidence: z.string(),
      cost: stat,
      confidence_from: z.string(),
      /** The label code, for styling the chip only; an unknown code is styled as unknown. */
      confidence: z.string().nullish(),
      confidence_label: z.string().nullish(),
    }),
  ),
  playbook: z.array(z.object({ rule, why: z.string(), based_on: z.array(z.string()), rule_text: z.string().nullish() })),
  next_100: z.array(
    z.object({
      target_id: z.string(),
      why: z.string(),
      /** null: the target has no baseline (the new-trader starter goal). */
      baseline_display: z.string().nullish(),
      /** The target for the next 100 trades. */
      target_display: z.string().nullish(),
    }),
  ),
  not_sure_yet: z.array(z.object({ segment_id: z.string(), note: z.string() })),
  footer: z.string(),
  /** Absent when the trader set no risk or target, and in older reports. */
  risk: riskReviewSchema.nullish(),
  cycle_review: cycleReviewSchema.optional(),
});

export type ResolvedReport = z.infer<typeof resolvedReportSchema>;
export type RuleSpec = ResolvedReport["playbook"][number]["rule"];
export type RiskReview = z.infer<typeof riskReviewSchema>;
export type CycleReview = z.infer<typeof cycleReviewSchema>;

export type ConfidenceLabel = (typeof CONFIDENCE_LABELS)[number];

/** What the report page renders. Only display strings and fixed labels. */
export type ReportView = { status: "pending" } | { status: "held" } | { status: "failed" } | { status: "ready"; report: ResolvedReport };
