/**
 * The report the worker stores in reports.report_enc (docs/worker-contract.md):
 * coach_engine.coach.resolve.ResolvedReport for a ready report, outcome codes
 * only for a held one. Every number the trader sees is already a display
 * string here; the web never formats a number (spec §9.3, §9.4).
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
    }),
  ),
  playbook: z.array(z.object({ rule, why: z.string(), based_on: z.array(z.string()) })),
  next_100: z.array(z.object({ target_id: z.string(), why: z.string() })),
  not_sure_yet: z.array(z.object({ segment_id: z.string(), note: z.string() })),
  footer: z.string(),
});

export type ResolvedReport = z.infer<typeof resolvedReportSchema>;
export type RuleSpec = ResolvedReport["playbook"][number]["rule"];

export type ConfidenceLabel = "strong" | "worth_testing" | "too_early" | "none";

/** What the report page renders. Only display strings and fixed labels. */
export type ReportView =
  | { status: "pending" }
  | { status: "held" }
  | { status: "failed" }
  | {
      status: "ready";
      report: ResolvedReport;
      /** finding_id -> confidence label, read from the EngineResult (a text field). */
      confidence: Record<string, ConfidenceLabel | undefined>;
    };
