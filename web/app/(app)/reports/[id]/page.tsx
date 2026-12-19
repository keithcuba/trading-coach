import { notFound } from "next/navigation";
import { AdoptProvider } from "@/components/report/adopt-context";
import { ReportBody } from "@/components/report/report-body";
import { getDb } from "@/db";
import { requireTrader } from "@/lib/auth";
import { keyWrapperFromEnv } from "@/lib/crypto";
import { activePlan } from "@/lib/plans";
import { findOwnReport, reportView } from "@/lib/reports";
import { listShareLinks } from "@/lib/share";
import { ADOPT_FORM_ID, AdoptPanel } from "./adopt-panel";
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
  const wrapper = keyWrapperFromEnv();
  const view = await reportView(row, wrapper);
  const canAdopt = view.status === "ready" && view.report.playbook.length > 0;
  // The ticks start from the current plan when it was adopted from this report.
  const plan = canAdopt ? await activePlan(db, wrapper, trader.id) : null;
  const adopted = plan?.sourceReportId === row.id ? plan.rules.flatMap((r) => (r.id ? [r.id] : [])) : [];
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
          {/* A plain download link, not next/link: the client router would treat the PDF
              route as a page and move the address there, and the share form's server
              action then posts to the PDF route (405). No `download` attribute: the route
              sends Content-Disposition: attachment, so a PDF saves without leaving the
              page, while an error (401/404/503) still shows its message as a page. */}
          <a href={`/api/reports/${row.id}/pdf`}>
            Download PDF
          </a>
        </p>
      )}
      {view.status === "ready" && <SharePanel reportId={row.id} links={links} />}
      <AdoptProvider formId={ADOPT_FORM_ID} adopted={adopted}>
        <ReportBody view={view} mode="owner" reportId={row.id} />
      </AdoptProvider>
      {canAdopt && <AdoptPanel reportId={row.id} />}
    </main>
  );
}
