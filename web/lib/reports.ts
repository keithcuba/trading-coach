/**
 * Loading a report for display. The page, the PDF route and the share page all
 * come through here, so the rules live in one place:
 *
 * - a trader sees only their own reports (another trader's id is "not found");
 * - report_enc is opened with the row's own context "reports:<trader_id>";
 * - a held report is never decrypted: its body holds outcome codes only, and
 *   the page shows a fixed sentence, never a number;
 * - engine_result_enc is never opened here: every string the page shows,
 *   labels included, is in the ResolvedReport (docs/worker-contract.md);
 * - a failed report shows a generic message, never jobs.error.
 */
import { and, eq } from "drizzle-orm";
import type { Db } from "@/db";
import { reports, type Report } from "@/db/schema";
import { decryptJson, type KeyWrapper } from "@/lib/crypto";
import { resolvedReportSchema, type ReportView } from "@/lib/report-types";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isUuid(id: string): boolean {
  return UUID_RE.test(id);
}

/** The trader's own report row, or null (unknown id, malformed id, or someone else's). */
export async function findOwnReport(db: Db, traderId: string, reportId: string): Promise<Report | null> {
  if (!isUuid(reportId)) return null;
  const [row] = await db
    .select()
    .from(reports)
    .where(and(eq(reports.id, reportId.toLowerCase()), eq(reports.traderId, traderId)));
  return row ?? null;
}

/** Turn a report row into what the page may show. Throws nothing for bad data: it becomes "failed". */
export async function reportView(row: Report, wrapper: KeyWrapper): Promise<ReportView> {
  switch (row.status) {
    case "pending":
      return { status: "pending" };
    case "held":
      // Deliberately not decrypted: nothing from a held report reaches the page.
      return { status: "held" };
    case "failed":
      return { status: "failed" };
    case "ready":
      break;
  }
  if (!row.reportEnc) return { status: "failed" };
  const context = { table: "reports", traderId: row.traderId };
  try {
    const parsed = resolvedReportSchema.safeParse(await decryptJson(row.reportEnc, wrapper, context));
    if (!parsed.success) {
      console.error(`report ${row.id}: report_enc is not a ResolvedReport`);
      return { status: "failed" };
    }
    return { status: "ready", report: parsed.data };
  } catch {
    // Never echo the error: it could carry decrypted text.
    console.error(`report ${row.id}: could not open report_enc`);
    return { status: "failed" };
  }
}
