import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { connection } from "next/server";
import { ReportBody } from "@/components/report/report-body";
import { getDb } from "@/db";
import { keyWrapperFromEnv } from "@/lib/crypto";
import { reportView } from "@/lib/reports";
import { findSharedReport } from "@/lib/share";

// A private link: keep it out of search engines and out of Referer headers.
export const metadata: Metadata = {
  title: "Shared report · Trading Coach",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

/** Public, read-only view of a shared report. Unknown or revoked tokens are a 404. */
export default async function SharedReportPage({ params }: { params: Promise<{ token: string }> }) {
  await connection();
  const { token } = await params;
  const row = await findSharedReport(getDb(), token);
  if (!row) notFound();
  const view = await reportView(row, keyWrapperFromEnv());
  // Only a ready report is worth showing to someone else.
  if (view.status !== "ready") notFound();
  return (
    <main>
      <h1>Shared trading report</h1>
      <p className="hint">Shared read-only by the trader.</p>
      <ReportBody view={view} mode="shared" reportId={row.id} />
    </main>
  );
}
