import Link from "next/link";
import { notFound } from "next/navigation";
import { ReportBody } from "@/components/report/report-body";
import { getDb } from "@/db";
import { requireTrader } from "@/lib/auth";
import { keyWrapperFromEnv } from "@/lib/crypto";
import { findOwnReport, reportView } from "@/lib/reports";
import { listShareLinks } from "@/lib/share";
import { AutoRefresh } from "./auto-refresh";
import { SharePanel } from "./share-panel";

export const metadata = { title: "Your report · Trading Coach" };

export default async function ReportPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const trader = await requireTrader();
  const db = getDb();
  // Someone else's report, or no such report: the same 404.
  const row = await findOwnReport(db, trader.id, id);
  if (!row) notFound();
  const view = await reportView(row, keyWrapperFromEnv());
  const links =
    view.status === "ready"
      ? (await listShareLinks(db, trader.id, row.id)).map((l) => ({
          id: l.id,
          createdAt: l.createdAt.toISOString().slice(0, 16).replace("T", " ") + " UTC",
        }))
      : [];

  return (
    <main>
      <h1>Your report</h1>
      {view.status === "pending" && <AutoRefresh />}
      {view.status === "ready" && (
        <p className="actions no-print">
          <Link href={`/api/reports/${row.id}/pdf`} prefetch={false}>
            Download PDF
          </Link>
        </p>
      )}
      {view.status === "ready" && <SharePanel reportId={row.id} links={links} />}
      <ReportBody view={view} mode="owner" reportId={row.id} />
    </main>
  );
}
